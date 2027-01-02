"""Wires the media store: downloads photos the team sends, blurs faces, feeds photo dumps."""
from __future__ import annotations

import os
import time as _time
from datetime import time, timedelta
from pathlib import Path

from app.channels.senders import SendError
from app.voice.stt import hear
from app.departments.buffer import BufferPublisher
from app.departments.publisher import (BUFFER_LINK_TTL_SECONDS, LINK_TTL_SECONDS, InstagramPublisher, Publisher,
                                       sign_media)
from app.media.cover import BrandKit, make_cover
from app.media.store import NEEDED, MediaAsset, MediaStore
from app.channels.ledger import SendLedger
from app.workflows.scheduler import Job


def legacy_face_check(d: dict) -> str:
    """Saved before face checks existed (ADR-0026): every photo, reel and board made before then needs the check,
    except the text-only announcements (post-*.jpg, win-*.jpg), which hold no photo."""
    if d.get("source") == "cover" and Path(d.get("path") or "").name.startswith(("post-", "win-")):
        return ""
    return NEEDED if d["kind"] in ("image", "video") else ""


def media_from(d: dict) -> MediaAsset:
    source = d.get("source", "")
    if source == "cover" and Path(d.get("path") or "").name.startswith("studio-"):
        source = "studio"                                   # boards adopted before they had their own source
    return MediaAsset(sha256=d["sha256"], kind=d["kind"], path=d["path"], activity=d.get("activity"),
                      faces=d.get("faces"), blurred_path=d.get("blurred_path"), sharpness=d.get("sharpness", 0.0),
                      width=d.get("width", 0), height=d.get("height", 0), source=source,
                      consent_keys=list(d.get("consent_keys") or []),
                      face_check=d["face_check"] if "face_check" in d else legacy_face_check(d),
                      face_checked_by=d.get("face_checked_by", ""),
                      created_at=d["created_at"], id=d["id"])   # consent is re-applied from the ledger, not stored


def attach_media(org, env: dict[str, str]) -> None:
    root = env.get("AOS_MEDIA_DIR") or os.path.join(os.path.dirname(env.get("AOS_DB_PATH") or "data/aos.db")
                                                    or "data", "media")
    org.media = MediaStore(root)
    org.media_pending = []           # [{"activity", "channel", "id", "kind"}]
    org.media_errors = []

    # Face checks (ADR-0026): a card's photos can't be published until an approver says they looked.
    def unchecked_faces(r) -> list[str]:
        return [m for m in r.media if m in org.media.assets and org.media.assets[m].needs_face_check]

    def mark_faces_checked(r, person: str) -> None:
        for m in unchecked_faces(r):
            org.media.assets[m].mark_faces_checked(person)

    org.desk.unchecked_faces = unchecked_faces
    org.desk.mark_faces_checked = mark_faces_checked

    if org.journal is not None:
        for d in org.journal.records("media"):
            a = media_from({**d, "path": org.media.here(d.get("path")) or "",
                            "blurred_path": org.media.here(d.get("blurred_path"))})
            org.media.assets[a.id] = a
        for d in org.journal.records("media_pending"):
            org.media_pending.extend(d.get("items", []))

    def on_pending(e) -> None:
        activity = e.subjects[0] if e.subjects else None
        kinds = e.payload.get("kinds") or ["image"] * len(e.payload.get("ids", []))
        for fid, kind in zip(e.payload.get("ids", []), kinds, strict=False):
            org.media_pending.append({"activity": activity, "channel": e.payload.get("channel"), "id": fid,
                                      "kind": kind})

    org.events.subscribe("media.pending", on_pending)

    def fetch(activity: str | None = None) -> int:
        """Download waiting files (all, or one activity's). Failed ones stay queued, tried at most 5 times."""
        done = 0
        keep = []
        for item in org.media_pending:
            if activity is not None and item.get("activity") != activity:
                keep.append(item)
                continue
            sender = org.senders.get(item.get("channel"))
            if sender is None or not hasattr(sender, "download"):
                keep.append(item)
                continue
            try:
                data = sender.download(item["id"])
                org.media.add(data, "image" if item.get("kind") == "image" else item.get("kind", "document"),
                              activity=item.get("activity"), source=f"{item.get('channel')}:{item['id']}")
                done += 1
            except (SendError, ValueError, OSError) as exc:
                item["tries"] = item.get("tries", 0) + 1
                org.media_errors.append(f"{item['id'][:12]}: {type(exc).__name__}")
                if item["tries"] < 5:
                    keep.append(item)
        org.media_pending = keep
        if done and hasattr(org, "apply_consents"):
            org.apply_consents()              # new photos of a session that already has class consent
        return done

    org.fetch_media = fetch

    def media_for(activity: str) -> list[MediaAsset]:
        fetch(activity)                      # make sure photos that just arrived are included
        return org.media.pick_for_dump(activity)

    org.social.media_for = media_for

    # -- voice notes: transcribe, then handle like typed text --------------------------------
    def voice_to_text(person: str, msg) -> str | None:
        voice = [i for i, k in enumerate(msg.media_kinds) if k in ("voice", "audio")]
        if msg.text or not voice:
            return None
        sender = org.senders.get(msg.channel)
        try:
            audio = sender.download(msg.media_ids[voice[0]]) if sender and hasattr(sender, "download") else None
        except SendError:
            audio = None
        if audio is None:
            return "I got a voice note but couldn't fetch it. Could you type it, or try again in a minute?"
        if org.router is None:
            return "I can't listen to voice notes until an AI key is set up. Could you type it for now?"
        text, problem = hear(org.router, audio, "voice.ogg", env=env)
        if not text:
            return problem
        msg.text, msg.heard = text, text
        keep = [i for i in range(len(msg.media_ids)) if i not in voice]
        msg.media_ids = [msg.media_ids[i] for i in keep]
        msg.media_kinds = [msg.media_kinds[i] for i in keep]
        return None

    org.dispatcher.preprocessors.append(voice_to_text)

    # -- documents: meeting transcripts become notes; other files get a clear answer, never a fake report --
    from app.media.transcripts import transcript_text

    def documents(person: str, msg) -> str | None:
        docs = [i for i, k in enumerate(msg.media_kinds) if k == "document"]
        if not docs:
            return None
        i = docs[0]
        name = msg.file_names[i] if i < len(msg.file_names) else ""
        sender = org.senders.get(msg.channel)
        readable = name.lower().endswith((".txt", ".vtt", ".srt", ".docx")) or not name
        if not readable:
            return ("I can read PDFs, photographed pages, transcripts (.txt, .vtt, .srt, .docx) and voice notes. "
                    "For other files, tell me what they're for.")
        try:
            data = sender.download(msg.media_ids[i]) if sender and hasattr(sender, "download") else None
        except SendError:
            data = None
        text = transcript_text(data, name) if data else None
        if not text:
            return "I couldn't read that file as a transcript. Could you send it as .txt or .docx?"
        msg.text = "notes: " + text
        keep = [j for j in range(len(msg.media_ids)) if j != i]
        msg.media_ids = [msg.media_ids[j] for j in keep]
        msg.media_kinds = [msg.media_kinds[j] for j in keep]
        return None

    org.dispatcher.preprocessors.append(documents)

    # -- reel drafts: rendered by a background job, never inside a chat reply ------------------
    org.reel_queue = []                 # [{"activity", "photos": [asset ids], "caption", "claims"}]
    if org.journal is not None:
        for d in org.journal.records("reel_queue"):
            org.reel_queue.extend(d.get("items", []))

    def queue_reel(subject: str, photos: list, draft) -> None:
        if len(photos) >= 4:
            org.reel_queue.append({"activity": subject, "photos": [p.id for p in photos], "caption": draft.text,
                                   "claims": {k: int(v) for k, v in draft.fact_claims.items()}})

    org.social.after_dump = queue_reel

    # -- brand covers: first slide of each photo dump, always from the face-safe version -------------
    kit = BrandKit.from_env(env)

    def cover_for(subject: str, photo: MediaAsset, title: str):
        src = photo.blurred_path if photo.faces else photo.path          # never an unblurred face on a cover
        if not src or not photo.review_path:
            return None
        act = org.dispatcher.activities
        on = next((a.on for a in act if f"activity:{a.id}" == subject), None)
        subtitle = (f"{on:%d %b %Y} · " if on else "") + org.settings.org_name
        out = os.path.join(str(org.media.root), "safe", f"cover-{photo.id}.jpg")
        try:
            make_cover(src, title, subtitle, out, kit)
        except (OSError, ValueError) as exc:
            org.media_errors.append(f"cover: {exc}")
            return None
        return org.media.add_cover(out, subject, face_check=NEEDED if photo.needs_face_check else "")

    if env.get("BRAND_COVERS", "1") == "1":
        org.social.make_cover = cover_for
    org.social.hindi = env.get("SOCIAL_HINDI") == "1"

    def pick_track(photos: int) -> dict | None:
        """A trending track cleared for apps (Instagram Audio API), long enough for the reel."""
        ig = org.publisher.instagram
        if not ig.audio_ready:
            return None
        from app.departments.publisher import InstagramError
        try:
            tracks = ig.trending_audio("music")
        except InstagramError as exc:
            org.media_errors.append(f"audio: {exc}")
            return None
        need = photos * 2500
        fit = [t for t in tracks if t.get("audio_id") and int(t.get("duration_in_ms") or 0) >= need]
        return (fit or [t for t in tracks if t.get("audio_id")] or [None])[0]

    def face_safe(p: MediaAsset) -> str | None:
        return p.blurred_path if p.faces else p.path

    def render_reels(now=None, *, size=(1080, 1920)) -> int:
        from app.core.facts import ClaimLevel
        from app.gate.outbound import OutboundAction
        from app.media.reel import make_reel
        made = 0
        while org.reel_queue:
            item = org.reel_queue.pop(0)
            photos = [org.media.assets[i] for i in item["photos"] if i in org.media.assets
                      and org.media.assets[i].review_path and face_safe(org.media.assets[i])]
            paths = [face_safe(p) for p in photos]                        # a reel never shows an unblurred face
            out = os.path.join(str(org.media.root), "safe", f"reel-{item['photos'][0]}.mp4")
            try:
                make_reel(paths, out, width=size[0], height=size[1])
            except (ValueError, RuntimeError, OSError) as exc:
                org.media_errors.append(f"reel: {exc}")
                continue
            reel = org.media.add_reel(out, item["activity"],
                                      face_check=NEEDED if any(p.needs_face_check for p in photos) else "")
            action = OutboundAction("post", "instagram", tier=1,
                                    fact_claims={k: ClaimLevel(v) for k, v in item["claims"].items()})
            track = pick_track(len(paths))
            if track is not None:
                preview = track.get("on_platform_audio_preview_link") or track.get("download_url") or ""
                sound = (f"trending sound attached automatically: {track.get('title', '?')}"
                         + (f" by {track['display_artist']}" if track.get("display_artist") else "")
                         + (f"; listen: {preview}" if preview else ""))
            else:
                sound = "no music yet: a trending sound is added in the app when posting"
            also = org.publisher.also_on(reel=True)
            text = ("Reel draft (" + str(len(paths)) + " photos, " + sound
                    + (", also to " + " and ".join(also) if also else "") + ")\n\n" + item["caption"])
            outcome = org.desk.submit(action, text, "ai:social (reel)", media=[reel.id])
            if outcome.request is not None and track is not None:
                org.publisher.reel_audio[outcome.request.id] = track
            if outcome.request is not None and outcome.notify:
                org.notify_card(outcome.request, outcome.notify)
            made += 1
        org.save_state()
        org.deliver()
        return made

    org.render_reels = render_reels
    org.savers.append(lambda journal: journal.put_record("reel_queue", "queue", {"items": org.reel_queue}))
    org.scheduler.add(Job("reels", time(0, 0), lambda now: render_reels(now), every=timedelta(minutes=3)))

    # Children's photos: unblurred originals with faces are kept 90 days unless covered by class consent.
    retention = int(env.get("MEDIA_RETENTION_DAYS") or 90)
    org.scheduler.add(Job("media_retention", time(2, 37),
                          lambda now: (org.media.purge_originals(now, retention), org.save_state())))

    def save(journal) -> None:
        for a in org.media.assets.values():
            journal.put_record("media", a.id, a)
        journal.put_record("media_pending", "queue", {"items": org.media_pending})

    org.savers.append(save)

    # -- publishing approved posts ------------------------------------------------------------
    secret = env.get("MEDIA_LINK_SECRET") or env.get("DASHBOARD_SECRET") or ""
    base = (env.get("PUBLIC_BASE_URL") or "").rstrip("/")

    def public_url(asset_id: str, ttl: int = LINK_TTL_SECONDS) -> str | None:
        a = org.media.assets.get(asset_id)
        if not (secret and base.startswith("https://") and a and a.postable_path):
            return None
        exp = int(_time.time()) + ttl
        return f"{base}/m/{asset_id}?e={exp}&s={sign_media(secret, asset_id, exp)}"

    def instagram_url(asset_id: str) -> str | None:
        """A signed link to the Instagram-shaped copy of a face-safe photo (made now, so the link serves it at once)."""
        a = org.media.assets.get(asset_id)
        if not (secret and base.startswith("https://") and a and a.postable_path):
            return None
        if a.kind != "image":
            return public_url(asset_id)
        try:
            org.media.instagram_copy(a)
        except OSError as exc:              # unreadable: no link, so the post goes to a person instead
            org.publisher.errors.append(f"instagram copy of {asset_id}: {type(exc).__name__}")
            return None
        exp = int(_time.time()) + LINK_TTL_SECONDS
        return f"{base}/m/{asset_id}?e={exp}&f=ig&s={sign_media(secret, asset_id, exp, 'ig')}"

    def media_paths(ids: list[str]) -> list[str]:
        return [org.media.assets[i].postable_path for i in ids
                if i in org.media.assets and org.media.assets[i].postable_path]

    org.media_link_secret = secret
    org.publisher = Publisher(desk=org.desk, gate=org.gate, handoffs=org.handoffs, events=org.events,
                              instagram=InstagramPublisher(env.get("IG_USER_ID"), env.get("IG_ACCESS_TOKEN"),
                                                           login=(env.get("IG_LOGIN") or "instagram").lower()),
                              media_paths=media_paths, public_url=public_url, notify_handoff=org.notify_handoff,
                              buffer=BufferPublisher(env.get("BUFFER_API_KEY")))
    org.publisher.instagram_url = instagram_url
    buffer_ttl = int(float(env.get("BUFFER_LINK_TTL_HOURS") or 0) * 3600) or BUFFER_LINK_TTL_SECONDS
    org.publisher.buffer_url = lambda asset_id: public_url(asset_id, ttl=buffer_ttl)
    from app.departments.platforms import FacebookPage, YouTubeShorts
    org.publisher.facebook = FacebookPage(env.get("FB_PAGE_ID"), env.get("FB_PAGE_TOKEN"))
    org.publisher.youtube = YouTubeShorts(env.get("YOUTUBE_CLIENT_ID"), env.get("YOUTUBE_CLIENT_SECRET"),
                                          env.get("YOUTUBE_REFRESH_TOKEN"), audited=env.get("YOUTUBE_AUDITED") == "1")
    org.social.also_on = lambda: org.publisher.also_on(reel=False)
    org.social.extra_channels = [c.strip().lower() for c in (env.get("SOCIAL_EXTRA_CHANNELS") or "").split(",")
                                 if c.strip().lower() in ("linkedin", "x")]
    org.events.subscribe("approval.approved", org.publisher.on_approved)
    org.events.subscribe("system.resumed", lambda e: (org.publisher.on_resumed(e), org.deliver()))
    if org.journal is not None:
        for d in org.journal.records("published"):
            org.publisher.published.update(d.get("map", {}))
            org.publisher.held.extend(d.get("held", []))
            org.publisher.waiting.update(d.get("waiting", {}))
            org.publisher.queued.update(d.get("queued", {}))
            org.publisher.reel_audio.update(d.get("audio", {}))
            org.publisher.cross.update(d.get("cross", {}))
            org.publisher.uncrossed.extend(d.get("uncrossed", []))
    org.publisher.ledger = SendLedger(org.journal, "post_out")
    org.savers.append(lambda journal: journal.put_record("published", "map", {
        "map": org.publisher.published, "held": org.publisher.held, "waiting": org.publisher.waiting,
        "queued": org.publisher.queued,
        "audio": org.publisher.reel_audio,
        "cross": org.publisher.cross, "uncrossed": org.publisher.uncrossed}))
    org.scheduler.add(Job("media_fetch", time(0, 0), lambda now: fetch(), every=timedelta(minutes=2)))
