"""Publishing approved posts.

With Instagram API keys (IG_USER_ID, IG_ACCESS_TOKEN): posts through the official API (Instagram Login,
content publishing). Instagram fetches the images from our server through short-lived signed links that
only ever serve the face-safe copies of an approved post.
Without keys, or when the API fails: the post becomes a guided hand-off for the social media lead.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time as _time
from collections.abc import Callable
from datetime import datetime, timezone

import httpx

from app.core.events import Event, EventLog
from app.core.floor import stepping_aside
from app.gate.outbound import Gate
from app.workflows.approvals import ApprovalDesk, ApprovalRequest
from app.workflows.handoffs import Handoff, HandoffDesk

LINK_TTL_SECONDS = 2 * 3600


def sign_media(secret: str, asset_id: str, expires: int) -> str:
    return hmac.new(secret.encode(), f"{asset_id}|{expires}".encode(), hashlib.sha256).hexdigest()[:40]


def check_media_sig(secret: str, asset_id: str, expires: int, sig: str) -> bool:
    return bool(secret) and expires > _time.time() and hmac.compare_digest(sign_media(secret, asset_id, expires), sig)


class InstagramError(Exception):
    pass


class InstagramPublisher:
    """Instagram's official publishing API.

    login="facebook" (Instagram API with Facebook Login, via the connected Facebook Page) is needed for trending
    audio on Reels (Instagram Audio API, June 2026). login="instagram" works for photos and silent Reels only.
    """

    def __init__(self, user_id: str | None, token: str | None, *, client: httpx.Client | None = None,
                 version: str | None = None, login: str = "instagram",
                 sleep: Callable[[float], None] | None = None) -> None:
        self.user_id, self.token = user_id, token
        self.version = version or os.environ.get("IG_GRAPH_VERSION", "v23.0")
        self.login = login
        self.host = "graph.facebook.com" if login == "facebook" else "graph.instagram.com"
        self.sleep = sleep or _time.sleep
        self._http = client

    @property
    def audio_ready(self) -> bool:
        return self.configured and self.login == "facebook"

    def _get(self, path: str, params: dict) -> dict:
        try:
            r = self.http.get(f"https://{self.host}/{self.version}/{path}",
                              params={**params, "access_token": self.token})
        except httpx.HTTPError as exc:
            raise InstagramError(f"instagram: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise InstagramError(f"instagram: HTTP {r.status_code}")
        return r.json()

    def trending_audio(self, kind: str = "music", query: str | None = None) -> list[dict]:
        """Audio cleared for apps; with no query, Instagram returns what's trending."""
        if not self.audio_ready:
            return []
        params = {"audio_type": kind, "user_id": self.user_id}
        if query:
            params["search_query"] = query
        return list(self._get("ig_audio", params).get("audio", []))

    def publish_reel(self, video_url: str, caption: str, audio_id: str | None = None, *,
                     tries: int = 30, wait: float = 10.0) -> str:
        if not self.configured:
            raise InstagramError("instagram not configured")
        data = {"media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true"}
        if audio_id and self.audio_ready:
            data["audio_configuration"] = json.dumps({"audio_id": audio_id, "audio_volume": 100,
                                                      "video_volume": 1})
        creation = self._post(f"{self.user_id}/media", data)["id"]
        for _ in range(tries):                         # Instagram processes the video before it can publish
            status = self._get(creation, {"fields": "status_code"}).get("status_code")
            if status == "FINISHED":
                break
            if status in ("ERROR", "EXPIRED"):
                raise InstagramError(f"instagram: reel processing {status.lower()}")
            with stepping_aside():                     # up to five minutes: everyone else goes on
                self.sleep(wait)
        else:
            raise InstagramError("instagram: reel still processing")
        return self._post(f"{self.user_id}/media_publish", {"creation_id": creation})["id"]

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=60)          # created on first use only
        return self._http

    @property
    def configured(self) -> bool:
        return bool(self.user_id and self.token)

    def _post(self, path: str, data: dict) -> dict:
        try:
            r = self.http.post(f"https://{self.host}/{self.version}/{path}",
                               data={**data, "access_token": self.token})
        except httpx.HTTPError as exc:
            raise InstagramError(f"instagram: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise InstagramError(f"instagram: HTTP {r.status_code}")      # never echo the token
        return r.json()

    def publish(self, image_urls: list[str], caption: str) -> str:
        if not self.configured:
            raise InstagramError("instagram not configured")
        if not image_urls:
            raise InstagramError("instagram needs at least one image")
        if len(image_urls) == 1:
            creation = self._post(f"{self.user_id}/media", {"image_url": image_urls[0], "caption": caption})["id"]
        else:
            children = [self._post(f"{self.user_id}/media", {"image_url": u, "is_carousel_item": "true"})["id"]
                        for u in image_urls[:10]]
            creation = self._post(f"{self.user_id}/media", {"media_type": "CAROUSEL", "children": ",".join(children),
                                                            "caption": caption})["id"]
        return self._post(f"{self.user_id}/media_publish", {"creation_id": creation})["id"]


CARD_HEADERS = ("Photo dump:", "Planned for ", "Reel draft")


def caption_of(draft: str) -> str:
    """Cards start with a header line ('Photo dump: ...', 'Planned for ...'); the caption is what follows."""
    if draft.startswith(CARD_HEADERS) and "\n\n" in draft:
        return draft.split("\n\n", 1)[1]
    return draft


class Publisher:
    def __init__(self, *, desk: ApprovalDesk, gate: Gate, handoffs: HandoffDesk, events: EventLog,
                 instagram: InstagramPublisher, media_paths: Callable[[list[str]], list[str]],
                 public_url: Callable[[str], str | None],
                 notify_handoff: Callable[[Handoff, list[str]], None], buffer=None) -> None:
        self.buffer = buffer                          # app.departments.buffer.BufferPublisher, for LinkedIn and X
        self.hold_until: Callable[[str], datetime | None] | None = None   # planned posts wait for their slot
        self.held: list[str] = []                     # approved while paused
        self.going: set[str] = set()                  # being published right now
        self.desk, self.gate, self.handoffs, self.events, self.instagram = desk, gate, handoffs, events, instagram
        self.media_paths, self.public_url, self.notify_handoff = media_paths, public_url, notify_handoff
        self.published: dict[str, str] = {}          # approval request id -> platform post id or "manual"
        self.suggest_sounds: Callable[[], list[str]] | None = None    # the trend scout's sounds this week
        self.errors: list[str] = []
        self.facebook = None                          # app.departments.platforms.FacebookPage (cross-posts)
        self.youtube = None                           # app.departments.platforms.YouTubeShorts (reels as Shorts)
        self.reel_audio: dict[str, dict] = {}         # request id -> the trending track chosen for that reel
        self.cross: dict[str, dict[str, str]] = {}    # request id -> platform -> post id

    def also_on(self, reel: bool) -> list[str]:
        """Where an approved Instagram post also goes, for the approval card."""
        out = []
        if self.facebook is not None and self.facebook.configured:
            out.append("Facebook")
        if reel and self.youtube is not None and self.youtube.configured:
            out.append("YouTube Shorts")
        return out

    def on_approved(self, e: Event) -> None:
        r = self.desk.requests.get(e.payload.get("request"))
        if r is None or r.action.kind != "post" or r.id in self.published or r.action.channel == "blog":
            return                                    # blog stories are published by PR (app/departments/pr.py)
        if self.hold_until is not None:
            until = self.hold_until(r.id)
            if until is not None and until > datetime.now(timezone.utc):
                return                                # a planned post: the scheduler publishes it on time
        self.publish(r)

    def paused(self) -> bool:
        return bool(self.gate.kill_switches & {"publishing", "all_outbound"})

    def on_resumed(self, e: Event) -> None:
        held, self.held = self.held, []
        for rid in held:
            r = self.desk.requests.get(rid)
            if r is not None and r.status.value == "approved" and rid not in self.published:
                self.publish(r)

    def publish(self, r: ApprovalRequest) -> str:
        if r.id in self.going:
            return "publishing"                       # Instagram is still working on it: never a second time
        self.going.add(r.id)
        try:
            return self._publish(r)
        finally:
            self.going.discard(r.id)

    def _publish(self, r: ApprovalRequest) -> str:
        if self.paused():
            if r.id not in self.held:
                self.held.append(r.id)               # approved, waiting for 'resume'
            return "held"
        caption = caption_of(r.draft)
        is_reel = any(p.endswith(".mp4") for p in self.media_paths(r.media))
        if r.action.channel in ("linkedin", "x") and self.buffer is not None and self.buffer.configured:
            urls = [u for u in (self.public_url(m) for m in r.media) if u]
            if len(urls) == len(r.media):
                try:
                    post_id = self.buffer.publish(r.action.channel, caption, urls)
                    self.published[r.id] = post_id
                    self.gate.record_sent(r.action, _today())
                    self.events.publish(Event(type="post.published", source="publisher",
                                              payload={"request": r.id, "channel": r.action.channel,
                                                       "post": post_id}))
                    return post_id
                except Exception as exc:  # BufferError or network: fall back to a person
                    self.errors.append(str(exc)[:200])
        audio = self.reel_audio.get(r.id)
        automatic = not is_reel or (audio is not None and self.instagram.audio_ready)   # reels need their sound
        if r.action.channel == "instagram" and self.instagram.configured and r.media and automatic:
            urls = [u for u in (self.public_url(m) for m in r.media) if u]
            if len(urls) == len(r.media):
                try:
                    if is_reel:
                        post_id = self.instagram.publish_reel(urls[0], caption, audio["audio_id"])
                    else:
                        post_id = self.instagram.publish(urls, caption)
                    self.published[r.id] = post_id
                    self.gate.record_sent(r.action, _today())
                    self.events.publish(Event(type="post.published", source="publisher",
                                              payload={"request": r.id, "channel": "instagram", "post": post_id}))
                    self._cross(r, caption, is_reel)
                    return post_id
                except InstagramError as exc:
                    self.errors.append(str(exc))
        self._manual(r, caption)
        self._cross(r, caption, is_reel)
        return "manual"

    def _cross(self, r: ApprovalRequest, caption: str, is_reel: bool) -> None:
        """The same approved post on the Facebook Page, and a reel as a YouTube Short."""
        if r.action.channel != "instagram" or not r.media:
            return
        from app.departments.platforms import PlatformError
        done = self.cross.setdefault(r.id, {})
        fb = self.facebook
        if fb is not None and fb.configured and "facebook" not in done:
            urls = [u for u in (self.public_url(m) for m in r.media) if u]
            if len(urls) == len(r.media):
                try:
                    done["facebook"] = fb.publish(urls, caption, video=is_reel)
                except PlatformError as exc:
                    self.errors.append(str(exc))
        yt = self.youtube
        if is_reel and yt is not None and yt.configured and "youtube" not in done:
            path = next((p for p in self.media_paths(r.media) if p.endswith(".mp4")), None)
            try:
                if path:
                    vid = yt.upload(path, caption)
                    done["youtube"] = vid
                    if not yt.audited:
                        self._make_public(r, vid)
            except (PlatformError, OSError) as exc:
                self.errors.append(str(exc)[:200])

    def _make_public(self, r: ApprovalRequest, video_id: str) -> None:
        h = Handoff(title="Make the YouTube Short public (one tap)",
                    why=("YouTube keeps uploads from new apps private until Google's free audit passes. The Short "
                         "is uploaded; it only needs switching to public."),
                    steps=["Open the link below (YouTube Studio).", "Set Visibility to Public and tap Save.",
                           "Tap Done here."],
                    needs="social.publish_manual", source=f"youtube:{r.id}",
                    link=f"https://studio.youtube.com/video/{video_id}/edit")
        h, people = self.handoffs.create(h)
        self.notify_handoff(h, people, [])

    def _sound_step(self) -> str:
        sounds = self.suggest_sounds() if self.suggest_sounds else []
        if sounds:
            return ("Tap the music icon and search one of this week's trending sounds: " + "; ".join(sounds[:3])
                    + ". If none fits, open Trending and pick an upbeat one.")
        return "Tap the music icon, open Trending, and pick an upbeat song that fits (preview a few)."

    def _manual(self, r: ApprovalRequest, caption: str) -> None:
        paths = self.media_paths(r.media)
        if any(p.endswith(".mp4") for p in paths):
            title, why = "Post this reel with a trending sound", (
                f"Approved by {r.decided_by}. Songs from Instagram's library can only be added in the app.")
            steps = ["Save the reel video sent with this card.",
                     "In Instagram, tap + and choose Reel, then pick the saved video.",
                     self._sound_step(),
                     "Tap Next, paste the caption below, and share.",
                     "Tap Done here."]
            caption = caption_of(caption.split("\n\n", 1)[1] if caption.startswith("Reel draft") else caption)
        else:
            n = len(r.media)
            title = f"Post this on {r.action.channel.capitalize()}"
            why = f"Approved by {r.decided_by}. Automatic posting isn't connected yet, so this one is by hand."
            steps = ([f"Save the {n} photo{'s' if n != 1 else ''} sent with this card (they're already face-safe)."]
                     if n else [])
            steps += [f"Open {r.action.channel.capitalize()} and start a new post"
                      + (" (select multiple photos, in the same order)." if n > 1 else "."),
                      "Copy the caption below and paste it.",
                      "Post it, then tap Done."]
        h = Handoff(title=title, why=why, steps=steps, needs="social.publish_manual", source=f"post:{r.id}",
                    copy=[["Caption", caption]])
        h, people = self.handoffs.create(h)
        self.published[r.id] = "manual"
        self.notify_handoff(h, people, paths)
        self.events.publish(Event(type="post.handed_off", source="publisher", payload={"request": r.id}))


def _today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date()
