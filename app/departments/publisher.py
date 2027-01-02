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
from dataclasses import replace
from datetime import datetime, timezone

import httpx

from app.channels.ledger import SendLedger
from app.core.events import Event, EventLog
from app.core.floor import stepping_aside
from app.departments.buffer import maybe_posted
from app.departments.post_limits import fit_instagram_caption
from app.gate.outbound import Gate
from app.workflows.approvals import ApprovalDesk, ApprovalRequest, ApprovalStatus
from app.workflows.handoffs import Handoff, HandoffDesk

LINK_TTL_SECONDS = 2 * 3600
# Buffer adds a post to its queue and posts it at the channel's next slot, which can be days away: its image links
# must still work then. Override with BUFFER_LINK_TTL_HOURS.
BUFFER_LINK_TTL_SECONDS = 7 * 24 * 3600


def sign_media(secret: str, asset_id: str, expires: int, variant: str = "") -> str:
    """variant "ig": the Instagram-shaped copy of the face-safe file (app/departments/post_limits.py)."""
    msg = f"{asset_id}|{variant}|{expires}" if variant else f"{asset_id}|{expires}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()[:40]


def check_media_sig(secret: str, asset_id: str, expires: int, sig: str, variant: str = "") -> bool:
    return bool(secret) and expires > _time.time() and hmac.compare_digest(
        sign_media(secret, asset_id, expires, variant), sig)


class InstagramError(Exception):
    unsure = False                       # True: it may have been posted, so it must not be sent again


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
        self.notes: list[str] = []                     # changes made so a post fits (shortened caption, ...)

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
        self.notes.clear()
        data = {"media_type": "REELS", "video_url": video_url, "caption": self._caption(caption),
                "share_to_feed": "true"}
        if audio_id and self.audio_ready:
            data["audio_configuration"] = json.dumps({"audio_id": audio_id, "audio_volume": 100,
                                                      "video_volume": 1})
        creation = self._post(f"{self.user_id}/media", data)["id"]
        self._wait_ready(creation, "reel", tries, wait)   # Instagram processes the video before it can publish
        return self._post(f"{self.user_id}/media_publish", {"creation_id": creation}, posts=True)["id"]

    def _wait_ready(self, creation: str, what: str, tries: int, wait: float) -> None:
        """Wait, a bounded time, until Instagram says the container is FINISHED; publishing earlier is refused."""
        for i in range(tries):
            status = self._get(creation, {"fields": "status_code"}).get("status_code")
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise InstagramError(f"instagram: {what} processing {status.lower()}")
            if i < tries - 1:
                with stepping_aside():                 # while it waits, everyone else goes on
                    self.sleep(wait)
        raise InstagramError(f"instagram: {what} still processing")

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=60)          # created on first use only
        return self._http

    @property
    def configured(self) -> bool:
        return bool(self.user_id and self.token)

    def _post(self, path: str, data: dict, *, posts: bool = False) -> dict:
        try:
            r = self.http.post(f"https://{self.host}/{self.version}/{path}",
                               data={**data, "access_token": self.token})
        except httpx.HTTPError as exc:
            raise maybe_posted(InstagramError(f"instagram: {type(exc).__name__}"), posts, exc) from exc
        if r.status_code != 200:
            raise maybe_posted(InstagramError(f"instagram: HTTP {r.status_code}"), posts, r)      # never echo the token
        return r.json()

    def _caption(self, caption: str) -> str:
        """Within Instagram's limits (2,200 characters, 30 hashtags); what had to change is noted."""
        fitted, notes = fit_instagram_caption(caption)
        self.notes.extend(f"instagram: {n}" for n in notes)
        return fitted

    def publish(self, image_urls: list[str], caption: str, *, tries: int = 10, wait: float = 3.0) -> str:
        if not self.configured:
            raise InstagramError("instagram not configured")
        if not image_urls:
            raise InstagramError("instagram needs at least one image")
        self.notes.clear()
        caption = self._caption(caption)
        if len(image_urls) == 1:
            creation = self._post(f"{self.user_id}/media", {"image_url": image_urls[0], "caption": caption})["id"]
            self._wait_ready(creation, "photo", tries, wait)
        else:
            children = [self._post(f"{self.user_id}/media", {"image_url": u, "is_carousel_item": "true"})["id"]
                        for u in image_urls[:10]]
            for child in children:                     # each picture is fetched and checked before the carousel
                self._wait_ready(child, "carousel photo", tries, wait)
            creation = self._post(f"{self.user_id}/media", {"media_type": "CAROUSEL", "children": ",".join(children),
                                                            "caption": caption})["id"]
            self._wait_ready(creation, "carousel", tries, wait)
        return self._post(f"{self.user_id}/media_publish", {"creation_id": creation}, posts=True)["id"]


CARD_HEADERS = ("Photo dump:", "Planned for ", "Reel draft", "Uploaded design by ")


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
        self.waiting: dict[str, str] = {}             # approved, but the gate said not now at send time: id -> why
        self.ledger = SendLedger(kind="post_out")     # with a database: what was posted, or may have been
        self.uncrossed: list[str] = []                # posted just before a crash: its other platforms still to do
        self.going: set[str] = set()                  # being published right now
        self.desk, self.gate, self.handoffs, self.events, self.instagram = desk, gate, handoffs, events, instagram
        self.media_paths, self.public_url, self.notify_handoff = media_paths, public_url, notify_handoff
        self.published: dict[str, str] = {}          # approval request id -> platform post id or "manual"
        self.suggest_sounds: Callable[[], list[str]] | None = None    # the trend scout's sounds this week
        self.errors: list[str] = []
        self.facebook = None                          # app.departments.platforms.FacebookPage (cross-posts)
        self.youtube = None                           # app.departments.platforms.YouTubeShorts (reels as Shorts)
        self.finished_video: Callable[[ApprovalRequest], bool] = lambda r: False     # uploaded ready to post
        self.reel_audio: dict[str, dict] = {}         # request id -> the trending track chosen for that reel
        self.cross: dict[str, dict[str, str]] = {}    # request id -> platform -> post id
        # Links to the Instagram-shaped copies of photos (aspect 4:5 to 1.91:1); None: the plain public links.
        self.instagram_url: Callable[[str], str | None] | None = None
        self.buffer_url: Callable[[str], str | None] | None = None      # longer-lived links for Buffer's queue
        self.queued: dict[str, str] = {}              # request id -> channel: in Buffer's queue, not yet confirmed up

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

    def _cleared(self, r: ApprovalRequest) -> bool:
        """The gate again, at the moment of sending: approval was checked earlier, but caps, facts, consent and
        do-not-contact can change in between. Not cleared: it stays queued with the reason, and is tried again."""
        d = self.gate.check(r.action, _today())
        if d.allowed:
            self.waiting.pop(r.id, None)
            return True
        why = "; ".join(d.reasons) or d.result.value
        if self.waiting.get(r.id) != why:             # say it once per reason, not on every retry
            self.errors.append(f"Post for {r.action.channel} ({r.id}) not sent: {why}. It stays queued and goes out "
                               "once that is fixed."[:300])
        self.waiting[r.id] = why
        return False

    def retry_waiting(self) -> int:
        """Posts the gate held at send time (a daily cap, an expired permission...): try each again."""
        n = 0
        for rid in list(self.waiting):
            r = self.desk.requests.get(rid)
            if r is None or r.status is not ApprovalStatus.APPROVED or rid in self.published:
                self.waiting.pop(rid, None)
                continue
            n += self.publish(r) not in ("held", "publishing")
        return n

    def _publish(self, r: ApprovalRequest) -> str:
        if self.paused():
            if r.id not in self.held:
                self.held.append(r.id)               # approved, waiting for 'resume'
            return "held"
        if not self._cleared(r):
            return "held"
        caption = caption_of(r.draft)
        is_reel = any(p.endswith(".mp4") for p in self.media_paths(r.media))
        fits = not is_reel and len(r.media) <= 4            # all Buffer is given here; anything more is done by hand
        if r.action.channel in ("linkedin", "x") and fits and self.buffer is not None and self.buffer.configured:
            link = self.buffer_url or self.public_url
            urls = [u for u in (link(m) for m in r.media) if u]
            if len(urls) == len(r.media):
                try:
                    post_id = self._once(r, r.action.channel,
                                         lambda: self.buffer.publish(r.action.channel, caption, urls))
                    if post_id is None:
                        self._manual(r, caption, check=True)
                        return "manual"
                    # Buffer took it into its queue (mode addToQueue): it goes up at the channel's next slot, so it
                    # is recorded as queued, not as published. Never sent again either way.
                    self.published[r.id] = post_id
                    self.queued[r.id] = r.action.channel
                    self.gate.record_sent(r.action, _today())
                    self.events.publish(Event(type="post.queued", source="publisher",
                                              payload={"request": r.id, "channel": r.action.channel,
                                                       "post": post_id, "via": "buffer"}))
                    self._notes(self.buffer, f"Sent {r.id} to {r.action.channel} through Buffer")
                    return post_id
                except Exception as exc:  # BufferError or network: fall back to a person
                    self.errors.append(str(exc)[:200])
        audio = self.reel_audio.get(r.id)
        automatic = (not is_reel or self.finished_video(r)                  # a person's own video has its sound
                     or (audio is not None and self.instagram.audio_ready))  # ours need one
        if r.action.channel == "instagram" and self.instagram.configured and r.media and automatic:
            link = self.public_url if is_reel or self.instagram_url is None else self.instagram_url
            urls = [u for u in (link(m) for m in r.media) if u]
            if len(urls) == len(r.media):
                try:
                    post_id = self._once(r, "instagram", lambda: (
                        self.instagram.publish_reel(
                            urls[0], caption, audio["audio_id"] if audio else None) if is_reel
                        else self.instagram.publish(urls, caption)))
                    if post_id is None:
                        self._manual(r, caption, check=True)
                        self._cross(r, caption, is_reel)
                        return "manual"
                    self.published[r.id] = post_id
                    self.gate.record_sent(r.action, _today())
                    self.events.publish(Event(type="post.published", source="publisher",
                                              payload={"request": r.id, "channel": "instagram", "post": post_id}))
                    self._notes(self.instagram, f"Posted {r.id} on Instagram")
                    self._cross(r, caption, is_reel)
                    return post_id
                except InstagramError as exc:
                    self.instagram.notes.clear()
                    self.errors.append(str(exc))
        self._manual(r, caption)
        self._cross(r, caption, is_reel)
        return "manual"

    def _notes(self, client, what: str) -> None:
        """What a platform client changed so the post fits its limits, said plainly."""
        notes, client.notes[:] = list(getattr(client, "notes", [])), []
        if notes:
            self.errors.append(f"{what}, but to fit its limits I {'; '.join(n.split(': ', 1)[-1] for n in notes)}."
                               [:300])

    # -- once, whatever happens (ADR-0023) ---------------------------------------------------------------
    def _once(self, r: ApprovalRequest, platform: str, send: Callable[[], str]) -> str | None:
        """Written down before it goes out. The post's id, also when an earlier attempt already posted it; None when it
        may or may not be up, so a person has to look. A plain failure is raised, and may be tried again."""
        key = f"{r.id}:{platform}"
        before = self.ledger.get(key)
        if before is not None:
            return before.get("post")
        self.ledger.begin(key, request=r.id, platform=platform, by=r.decided_by or "",
                          main=platform == r.action.channel)
        try:
            with stepping_aside():                        # uploads take a while: everyone else goes on
                post_id = str(send())
        except Exception as exc:
            no_id_back = isinstance(exc, (KeyError, ValueError, TypeError))      # an answer we couldn't read
            if not getattr(exc, "unsure", no_id_back):
                self.ledger.refused(key)
                raise
            self.errors.append(str(exc)[:200] or type(exc).__name__)
            self.ledger.left(key, sure=False)
            return None
        self.ledger.left(key, post=post_id)
        return post_id

    def may_be_up(self, rid: str) -> list[str]:
        """The platforms where nobody can be sure whether this post is up."""
        return [d["platform"] for d in self.ledger.entries.values() if d["request"] == rid and d["state"] == "unsure"]

    def settle(self) -> int:
        """At start-up: posts that went out before that was saved. Nothing is posted again; what nobody can be sure of
        becomes a job to look."""
        n = 0
        for d in list(self.ledger.entries.values()):
            r = self.desk.requests.get(d["request"])
            cut_off = d["state"] == "sending"
            if cut_off:
                d = self.ledger.left(d["key"], sure=False)
            known = r is None or (r.id in self.published if d["main"] else d["platform"] in self.cross.get(r.id, {}))
            if known:
                continue
            n += 1
            if not d["main"]:
                self.cross.setdefault(r.id, {})[d["platform"]] = d.get("post") or "unsure"
                if d["state"] == "unsure":
                    self._look(r, d["platform"])
                elif d["platform"] == "youtube" and self.youtube is not None and not self.youtube.audited:
                    self._make_public(r, d["post"])
                continue
            if r.status is ApprovalStatus.PENDING and d["by"]:         # the approval was lost with the rest
                r.status, r.decided_by, r.action = ApprovalStatus.APPROVED, d["by"], replace(r.action, approver=d["by"])
                # So was the face check made in the same tap (ADR-0026): a post is only written down here once each
                # of its photos had a postable (checked) link, so the approver's look is restored with the approval.
                # Without it, the post that is already up could never be copied to the other platforms.
                if self.desk.unchecked_faces(r):
                    self.desk.mark_faces_checked(r, d["by"])
                    self.desk.audit.record(d["by"], "media.faces_checked", r.id, "restored",
                                           "the post went out before the face check was saved")
            if d["state"] == "unsure":
                self._manual(r, caption_of(r.draft), check=True)
            else:
                self.published[r.id] = d["post"]
                self.gate.record_sent(r.action, datetime.fromisoformat(d["at"]).date())
            self.uncrossed.append(r.id)
        return n

    def _cross_cleared(self, r: ApprovalRequest, platform: str) -> bool:
        """A cross-post is the same post, already counted: every check again but the daily cap."""
        d = self.gate.check(replace(r.action, channel=platform), _today(), ignore_caps=True)
        if not d.allowed:
            self.errors.append(f"Post {r.id} not copied to {platform}: {'; '.join(d.reasons)}"[:300])
        return d.allowed

    def finish(self) -> int:
        """The other platforms of a post that a crash interrupted."""
        todo, self.uncrossed = self.uncrossed, []
        for rid in todo:
            r = self.desk.requests.get(rid)
            if r is not None and self.paused():
                self.uncrossed.append(rid)
            elif r is not None and r.status is ApprovalStatus.APPROVED:
                self._cross(r, caption_of(r.draft), any(p.endswith(".mp4") for p in self.media_paths(r.media)))
        return len(todo)

    def _look(self, r: ApprovalRequest, platform: str) -> None:
        name = {"facebook": "the Facebook Page", "youtube": "YouTube"}.get(platform, platform.capitalize())
        h, people = self.handoffs.create(Handoff(
            title=f"Check whether this post is on {name}",
            why="I was cut off while posting it, so I can't tell. I won't post it there again myself.",
            steps=[f"Open {name} and look for the post copied below.",
                   "If it isn't there, add it by hand if you want it.",
                   "Tap Done here."],
            needs="social.publish_manual", source=f"check:{platform}:{r.id}", copy=[["Caption", caption_of(r.draft)]]))
        self.notify_handoff(h, people, [])

    def _cross(self, r: ApprovalRequest, caption: str, is_reel: bool) -> None:
        """The same approved post on the Facebook Page, and a reel as a YouTube Short."""
        if r.action.channel != "instagram" or not r.media:
            return
        from app.departments.platforms import PlatformError
        done = self.cross.setdefault(r.id, {})
        fb = self.facebook
        if fb is not None and fb.configured and "facebook" not in done and self._cross_cleared(r, "facebook"):
            urls = [u for u in (self.public_url(m) for m in r.media) if u]
            if len(urls) == len(r.media):
                try:
                    post_id = self._once(r, "facebook", lambda: fb.publish(urls, caption, video=is_reel))
                    done["facebook"] = post_id or "unsure"
                    if post_id is None:
                        self._look(r, "facebook")
                except PlatformError as exc:
                    self.errors.append(str(exc))
        yt = self.youtube
        if is_reel and yt is not None and yt.configured and "youtube" not in done and self._cross_cleared(r, "youtube"):
            path = next((p for p in self.media_paths(r.media) if p.endswith(".mp4")), None)
            try:
                if path:
                    vid = self._once(r, "youtube", lambda: yt.upload(path, caption))
                    done["youtube"] = vid or "unsure"
                    if vid is None:
                        self._look(r, "youtube")
                    elif not yt.audited:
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

    def _manual(self, r: ApprovalRequest, caption: str, *, check: bool = False) -> None:
        """A job for a person. `check`: it may be up already, so they look first."""
        paths = self.media_paths(r.media)
        if any(p.endswith(".mp4") for p in paths) and (r.action.channel != "instagram" or self.finished_video(r)):
            where = r.action.channel.capitalize()
            title, why = f"Post this video on {where}", (
                f"Approved by {r.decided_by}. Automatic posting isn't connected for it, so this one is by hand.")
            steps = ["Save the video sent with this card. It is finished: nothing needs adding.",
                     f"Open {where} and start a new post with the saved video.",
                     "Paste the caption below, and share.", "Tap Done here."]
        elif any(p.endswith(".mp4") for p in paths):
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
        if check:
            where = r.action.channel.capitalize()
            title = f"Check {where} first, then post this only if it isn't there"
            why = f"Approved by {r.decided_by}. I was cut off while posting it, so it may already be up."
            steps = [f"Open {where} and look for this post. If it's there, tap Done: nothing else to do.",
                     *(f"If it isn't there: {s[0].lower()}{s[1:]}" if i == 0 else s for i, s in enumerate(steps))]
        h = Handoff(title=title, why=why, steps=steps, needs="social.publish_manual", source=f"post:{r.id}",
                    copy=[["Caption", caption]])
        h, people = self.handoffs.create(h)
        self.published[r.id] = "manual"
        self.notify_handoff(h, people, paths)
        self.events.publish(Event(type="post.handed_off", source="publisher", payload={"request": r.id}))


def _today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date()
