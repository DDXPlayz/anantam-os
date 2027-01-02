"""The Social Studio's own API: dropping photos in, the labelled library, drafts and permissions (ADR-0018).

Same sign-in cookie and X-CSRF token as the rest of the command center. Who may do what:
  posts.view      see drafts and finished pictures
  posts.upload    put in finished designs of their own, and change, send or take back those (ADR-0034)
  posts.draft     the photo library (it shows children's faces and names), adding photos, making drafts
  people.manage   record or withdraw permission to show faces, name people, delete photos for good
  posts.approve_routine   review a draft, so the pipeline learns from it
  decisions.founder       standing rules: keep or drop a whole design, "always" in a review

  POST   /api/v1/studio/batches                 {"event" | "event_name", "day"}: start a drop
  PUT    /api/v1/studio/upload?batch=&name=&modified=   one file, as the raw body (a photo, a video or a zip)
  GET    /api/v1/studio/overview                everything the page's header needs: progress, counts, status
  POST   /api/v1/studio/pause                   {"on"}: pause or carry on looking at photos
  GET    /api/v1/studio/photos                  search and filter; GET /photos/{id}/{thumb|work|safe} the pictures
  POST   /api/v1/studio/photos/edit             {"ids", ...labels}; /photos/{discard|restore|erase} {"ids"}
  POST   /api/v1/studio/photos/{id}/blur        {"box": [x, y, w, h] in 0..1} or {"clear": true}
  GET    /api/v1/studio/events                  POST /events/{id} {"name", "day"}; /events/{id}/merge {"into"}
  POST   /api/v1/studio/faces                   {"event" | "photo", "allow", "scopes", "confirm": true}
  GET    /api/v1/studio/people                  POST /people/switch, /people/name, /people/forget
  GET    /api/v1/studio/drafts                  POST /drafts; /drafts/{id} (edit);
                                                /drafts/{id}/{another|design|options|submit|back|delete}
  POST   /api/v1/studio/drafts/{id}/versions/{rev}   go back to an earlier version
  POST   /api/v1/studio/drafts/{id}/review      {"verdict", "score", "words", "about", "always"}: it learns
  GET    /api/v1/studio/designs                 every design, where it stands, what has been learned
  POST   /api/v1/studio/designs                 {"ids", "keep", "words"}; /designs/settle {"about", "keep", "words"}
  GET    /api/v1/studio/boards/{path}           a finished picture or reel
  PUT    /api/v1/studio/own/upload?name=        one finished picture or video, as the raw body
  POST   /api/v1/studio/own                     {"files", "title", "caption", "channel", "post_at"}: a draft from them
  POST   /api/v1/studio/own/{id}/faces          {"say": "allowed" | "not_faces" | "hide", "confirm": true}
  GET    /api/v1/studio/schedule                every post waiting or planned, whoever made it
  POST   /api/v1/studio/posts/{request}/when    {"at"}: move it (people who can approve it)
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from app.api.command_center import _require_operator, _require_perm
from app.identity.assurance import need_strong
from app.studio.intake import MAX_PHOTO, MAX_VIDEO, MAX_ZIP, NotAPhoto, kind_of
from app.studio import own
from app.studio.service import StudioError
from app.studio.vision import CATEGORIES

ID = re.compile(r"[0-9a-f]{8,16}")
LABELS = ("event", "category", "tags", "people", "caption", "favourite", "day")
PICTURE = {"Cache-Control": "private, max-age=600", "X-Content-Type-Options": "nosniff"}


def build_studio_router(state) -> APIRouter:
    router = APIRouter(prefix="/api/v1/studio", tags=["studio"])
    if state.org is not None and getattr(state.org, "studio", None) is not None:
        state.org.studio.on_org = lambda fn: state.worker.submit(fn)
        state.org.studio.changed = lambda: moved()

    def desk():
        got = getattr(state.org, "studio", None) if state.org is not None else None
        if got is None:
            raise HTTPException(status_code=503,
                                detail="The studio needs a database: start Arthur with python -m app.run.")
        return got

    def person(request: Request, perm: str, write: bool = False) -> str:
        who = _require_operator(request, state, check_csrf=write)
        _require_perm(state, who, perm)
        return who

    def can(who: str, perm: str) -> bool:
        return state.org.access.can(who, perm)

    def uploads(who: str) -> bool:
        return can(who, "posts.upload") or can(who, "posts.draft")

    def may_change(who: str, d: dict | None) -> bool:
        return can(who, "posts.draft") or bool(d and d["own"] and d["by"] == who and can(who, "posts.upload"))

    def maker(request: Request, did: str) -> str:
        who = person(request, "posts.view", write=True)
        if not may_change(who, desk().studio.draft(did)):
            raise HTTPException(status_code=403, detail="You can only change designs you uploaded yourself.")
        return who

    async def save_to(request: Request, path: Path, name: str, limit: int) -> None:
        """The raw body into a file, or nothing at all."""
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(status_code=413, detail=f"{name}: too large")
        if desk().lib.space()["free_gb"] < 2:
            raise HTTPException(status_code=507, detail="The disk is almost full. Free some space, then try again.")
        wrote, done = 0, False
        try:
            with open(path, "wb") as f:
                async for chunk in request.stream():
                    wrote += len(chunk)
                    if wrote > limit:
                        raise HTTPException(status_code=413, detail=f"{name}: too large")
                    await asyncio.to_thread(f.write, chunk)
            done = True
        finally:
            if not done:
                path.unlink(missing_ok=True)

    async def body(request: Request) -> dict:
        try:
            got = await request.json()
        except ValueError:
            got = None
        if not isinstance(got, dict):
            raise HTTPException(status_code=400, detail="Send a JSON object.")
        return got

    async def aside(fn: Callable, *args):
        """Library work: thread-safe, so it stays off the organisation's own thread."""
        return await _say(asyncio.to_thread(fn, *args))

    async def on_org(fn: Callable, *args):
        return await _say(state.run(fn, *args))

    def moved() -> None:
        pulse = getattr(state, "pulse", None)
        if pulse is not None:
            pulse.bump()

    # -- shapes the page reads ----------
    def photo_view(p: dict, events: dict) -> dict:
        s, ev = desk(), events.get(p["event"]) or {}
        return {"id": p["id"], "kind": p["kind"], "status": p["status"], "why": p["why"], "event": p["event"],
                "event_name": ev.get("name", ""), "taken": p["taken"], "taken_from": p["taken_from"],
                "category": p["category"], "tags": p["tags"], "people": p["people"], "caption": p["caption"],
                "score": p["score"], "reasons": p["look"].get("reasons", []), "faces": p["faces"],
                "face_state": s.faces_of(p),
                "favourite": bool(p["favourite"]), "used": p["used"], "width": p["width"], "height": p["height"],
                "name": p["name"], "same_as": p["same_as"], "seconds": p["look"].get("seconds"),
                "described": bool(p["look"].get("described"))}

    def draft_view(d: dict, who: str) -> dict:
        s = desk()
        r = s.request_of(d)
        keep = ("id", "at", "by", "kind", "channel", "format", "brief", "event", "photos", "slides", "ground", "layout",
                "made_with", "designer", "headline", "second", "detail", "slug", "caption", "written_by", "written",
                "status", "step", "problem", "boards", "video", "checks", "blurred", "post_at", "left_out", "rev",
                "why", "measure", "reviews", "own", "not_faces")
        out = {k: d[k] for k in keep}
        out["from_chat"] = bool(d["post_request"])
        out["files"] = [{k: f[k] for k in ("id", "name", "kind", "w", "h", "seconds")} for f in d["files"]]
        out["mine"], out["maker"] = may_change(who, d), d["by"]      # "by" is who decided on it
        out["versions"] = [{k: v[k] for k in ("rev", "at", "boards", "made_with", "ground", "headline", "measure",
                                              "problems")} for v in d["versions"]]
        o = d["options"]
        out["options"] = {"total": o["total"], "left": len(o["wait"]), "items": o["items"]} if o else None
        out.update(s.stage(d))
        if r is not None:                                       # a caption rewritten after "Change" is on the request
            from app.departments.publisher import caption_of
            out["caption"] = caption_of(r.draft)
        out["can_move"] = bool(r and can(who, r.needs) and out["stage"] in ("waiting", "planned"))
        out["can_approve"] = bool(r and r.status.value == "pending" and can(who, r.needs))
        return out

    # -- header ----------
    @router.get("/overview")
    async def overview(request: Request) -> dict:
        who = person(request, "posts.view")
        s = desk()

        def read() -> dict:
            photos = can(who, "posts.draft")
            org = state.org
            return {"can": {"draft": photos, "upload": uploads(who), "manage": can(who, "people.manage"),
                            "teach": can(who, "decisions.founder"),
                            "review": can(who, "posts.approve_routine") or can(who, "decisions.founder")},
                    "progress": s.intake.progress() if photos else None, "space": s.lib.space() if photos else None,
                    "folder": str(s.lib.root) if can(who, "people.manage") else "",
                    "inboxes": [str(p) for p in s.intake.inboxes] if can(who, "people.manage") else [],
                    "pipeline": dict(s.studio.status(), designs_left=s.designs_left(), designs_a_day=s.design_cap),
                    "sees": s.vision.available, "faces_model": s.intake.faces.installed, "grouping": s.people.grouping,
                    "accounts": {"instagram": org.publisher.instagram.configured,
                                 "buffer": bool(org.publisher.buffer and org.publisher.buffer.configured)},
                    "claude_writes": org.social.lane is not None, "name": org.settings.org_name,
                    "handle": org.settings.instagram_handle or "", "categories": list(CATEGORIES),
                    "public": s.public, "paused": org.publisher.paused(),
                    "browser": s.pipeline.browser(),
                    "events_cleared": sum(1 for e in s.lib.events() if s.cleared(e)) if photos else 0}
        return await aside(read)

    # -- dropping photos in ----------
    @router.post("/batches")
    async def start_batch(request: Request) -> dict:
        who = person(request, "posts.draft", write=True)
        b = await body(request)
        try:
            bid = await aside(lambda: desk().intake.batch(who, str(b.get("event_name") or ""), str(b.get("day") or ""),
                                                          "browser", str(b.get("event") or "")))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="The day should look like 2026-12-05.") from exc
        return {"id": bid}

    @router.put("/upload")
    async def upload(request: Request, batch: str, name: str, modified: int = 0) -> dict:
        who = person(request, "posts.draft", write=True)
        s = desk()
        name = Path(name.replace("\\", "/")).name[:200]
        is_zip = name.lower().endswith(".zip")
        kind = kind_of(name)
        if s.lib.one("SELECT id FROM batches WHERE id=?", (batch,)) is None:
            raise HTTPException(status_code=404, detail="Start the drop again: that one isn't known here.")
        if not is_zip and kind is None:
            raise HTTPException(status_code=415, detail=f"{name}: not a photo or a video")
        limit = MAX_ZIP if is_zip else MAX_PHOTO if kind == "image" else MAX_VIDEO
        path = s.intake.waiting_file(name)
        await save_to(request, path, name, limit)
        when = datetime.fromtimestamp(modified / 1000, timezone.utc).astimezone(s.intake.tz).replace(tzinfo=None) \
            if 0 < modified < 4e12 else None
        try:
            if is_zip:
                got = await asyncio.to_thread(lambda: s.intake.accept_zip(path, batch, by=who))
                out = {"status": "zip", **got}
            else:
                out = await asyncio.to_thread(lambda: s.intake.accept(path, name, batch, by=who, modified=when))
        except NotAPhoto as exc:
            raise HTTPException(status_code=415, detail=str(exc)) from exc
        return out

    @router.post("/pause")
    async def pause(request: Request) -> dict:
        person(request, "posts.draft", write=True)
        desk().intake.paused = bool((await body(request)).get("on"))
        moved()
        return {"paused": desk().intake.paused}

    # -- the library ----------
    @router.get("/photos")
    async def photos(request: Request, status: str = "kept", event: str = "", category: str = "", who_in: str = "",
                     text: str = "", min_score: int = 0, favourite: bool = False, batch: str = "", kind: str = "",
                     sort: str = "newest", limit: int = 60, offset: int = 0) -> dict:
        person(request, "posts.draft")
        s = desk()

        def read() -> dict:
            got, total = s.lib.find(status=status or None, event=event or None, category=category or None,
                                    person=who_in or None, text=text[:200], min_score=min_score, favourite=favourite,
                                    batch=batch or None, kind=kind or None, sort=sort, limit=max(1, min(200, limit)),
                                    offset=max(0, offset))
            events = {e["id"]: e for e in s.lib.events()}
            return {"total": total, "photos": [photo_view(p, events) for p in got]}
        return await aside(read)

    @router.get("/photos/{pid}")
    async def one_photo(pid: str, request: Request) -> dict:
        person(request, "posts.draft")
        s = desk()
        p = s.lib.photo(pid)
        if p is None:
            raise HTTPException(status_code=404, detail="That photo isn't in the library.")
        return dict(photo_view(p, {e["id"]: e for e in s.lib.events()}), boxes=p["boxes"], file=p["path"],
                    look={k: v for k, v in p["look"].items() if k not in ("reasons",)})

    @router.get("/photos/{pid}/{size}")
    async def picture(pid: str, size: str, request: Request) -> FileResponse:
        person(request, "posts.draft")
        if size not in ("thumb", "work", "safe") or not ID.fullmatch(pid):
            raise HTTPException(status_code=404)
        path = desk().lib.inner / size / f"{pid}.jpg"
        if not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="image/jpeg", headers=PICTURE)

    @router.post("/photos/edit")
    async def edit(request: Request) -> dict:
        who = person(request, "posts.draft", write=True)
        b = await body(request)
        ids = _ids(b)
        bad = set(b) - {"ids", "add_tags", *LABELS}
        if bad:
            raise HTTPException(status_code=400, detail=f"unknown labels: {', '.join(sorted(bad))}")
        if "people" in b and not can(who, "people.manage"):
            raise HTTPException(status_code=403, detail="Only the founder or a co-founder can name people.")
        n = await aside(_label, desk(), ids, b)
        moved()
        return {"changed": n}

    @router.post("/photos/{verb}")
    async def move(verb: str, request: Request) -> dict:
        who = person(request, "posts.draft", write=True)
        b = await body(request)
        ids, s = _ids(b), desk()
        if verb == "erase":
            _require_perm(state, who, "people.manage")
            if b.get("confirm") is not True:
                raise HTTPException(status_code=400, detail="Deleting for good needs confirming.")
            out = {"changed": 0, "pulled_back": 0, "already_posted": 0}
            for pid in ids:
                got = await on_org(s.erase, who, pid)
                out["changed"] += 1
                out["pulled_back"] += got["pulled_back"]
                out["already_posted"] += got["already_posted"]
            moved()
            return out
        if verb not in ("discard", "restore"):
            raise HTTPException(status_code=404)

        def run() -> int:
            n, events = 0, set()
            for pid in ids:
                p = s.lib.photo(pid)
                if p is None or p["status"] in ("waiting", "failed"):
                    continue
                s.lib.discard(pid, "set aside by hand", by_person=True) if verb == "discard" else s.lib.restore(pid)
                events.add(p["event"])
                n += 1
            for e in events - {None}:
                s.lib.write_index(e)
            return n
        n = await aside(run)
        moved()
        return {"changed": n}

    @router.post("/photos/{pid}/blur")
    async def blur(pid: str, request: Request) -> dict:
        """A face the finder missed, or one it invented: a person has the last word on what is hidden."""
        who = person(request, "posts.draft", write=True)
        b, s = await body(request), desk()
        if b.get("clear") is True:                      # showing what the finder hid is a permission, not a label
            _require_perm(state, who, "people.manage")
            state.org.audit.record(who, "photo.unblurred", pid, "cleared", "said there are no faces")

        def run() -> dict:
            p = s.lib.photo(pid)
            if p is None or p["kind"] != "image" or not p["width"]:
                raise StudioError("That photo can't be changed.")
            boxes = [] if b.get("clear") is True else list(p["boxes"])
            if b.get("clear") is not True:
                try:
                    x, y, w, h = (min(1.0, max(0.0, float(v))) for v in b["box"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise StudioError("Draw a box over the face.") from exc
                w, h = min(w, 1 - x), min(h, 1 - y)
                if w < 0.005 or h < 0.005:
                    raise StudioError("That box is too small.")
                boxes.append([int(x * p["width"]), int(y * p["height"]), int(w * p["width"]), int(h * p["height"])])
            s.intake.make_safe(pid, boxes, (p["width"], p["height"]))
            s.lib.update(pid, boxes=boxes, faces=len(boxes), touched=1)
            s.studio.drop_old(lambda v: pid in v["photos"])   # they were drawn before this face was hidden
            for d in s.studio.using(photo=pid):
                if s.stage(d)["can_edit"]:                    # one being drawn right now may have the old copy: again
                    s.studio.redraw(d["id"])
            return {"faces": len(boxes), "boxes": boxes}
        out = await aside(run)
        moved()
        return out

    # -- events ----------
    @router.get("/events")
    async def events(request: Request) -> dict:
        person(request, "posts.draft")
        s = desk()

        def read() -> list[dict]:
            from app.studio.picker import consent_key
            out = []
            for e in s.lib.events():
                c = state.org.gate.consents.get(consent_key(e))
                out.append(dict(e, auto=bool(e["auto"]), faces_allowed=sorted(c.scopes) if c else []))
            return out
        return {"events": await aside(read)}

    @router.post("/events/{eid}")
    async def rename_event(eid: str, request: Request) -> dict:
        person(request, "posts.draft", write=True)
        b, s = await body(request), desk()

        def run() -> None:
            ev = s.lib.event(eid)
            if ev is None:
                raise StudioError("That event isn't in the library.")
            name = re.sub(r"\s+", " ", str(b.get("name") or ev["name"])).strip()[:80]
            day = str(b.get("day") or ev["day"])
            try:
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError as exc:
                raise StudioError("The day should look like 2026-12-05.") from exc
            s.lib.run("UPDATE events SET name=?, day=?, auto=0 WHERE id=?", (name, day, eid))
            s.intake.refile(eid)
        await aside(run)
        moved()
        return {"ok": True}

    @router.post("/events/{eid}/merge")
    async def merge_event(eid: str, request: Request) -> dict:
        person(request, "posts.draft", write=True)
        b, s = await body(request), desk()

        def run() -> int:
            into = str(b.get("into") or "")
            if s.lib.event(eid) is None or s.lib.event(into) is None or into == eid:
                raise StudioError("Pick two different events.")
            ids = [r["id"] for r in s.lib.rows("SELECT id FROM photos WHERE event=?", (eid,))]
            s.lib.run("UPDATE photos SET event=? WHERE event=?", (into, eid))
            s.lib.run("UPDATE batches SET event=? WHERE event=?", (into, eid))
            s.lib.run("DELETE FROM events WHERE id=?", (eid,))
            for pid in ids:
                s.lib.file_away(pid)
            s.lib.write_index(into)
            return len(ids)
        n = await aside(run)
        await on_org(s.recheck)                   # permission belongs to an event; these changed theirs
        moved()
        return {"moved": n}

    # -- permission to show faces ----------
    @router.post("/faces")
    async def faces(request: Request) -> dict:
        who = person(request, "people.manage", write=True)
        b, s = await body(request), desk()
        where = {"event": str(b.get("event") or ""), "photo": str(b.get("photo") or "")}
        if bool(where["event"]) == bool(where["photo"]):
            raise HTTPException(status_code=400, detail="Pick one event or one photo.")
        if b.get("allow") is True:
            need_strong("showing children's faces")
            if b.get("confirm") is not True:
                raise HTTPException(status_code=400,
                                    detail="Confirm that signed permission is held for everyone in it.")
            await on_org(lambda: s.allow_faces(who, [str(x) for x in b.get("scopes") or []], **where))
            out = {"ok": True}
        else:
            out = await on_org(lambda: s.withdraw_faces(who, **where))
        moved()
        return out

    # -- people ----------
    @router.get("/people")
    async def people(request: Request) -> dict:
        who = person(request, "posts.draft")
        s = desk()
        manage = can(who, "people.manage")
        return await aside(lambda: {"named": s.people.named(), "grouping": s.people.grouping,
                                    "model": s.intake.faces.installed, "groups": s.people.groups() if manage else []})

    @router.get("/people/face/{fid}")
    async def face(fid: str, request: Request) -> Response:
        person(request, "people.manage")
        data = await aside(desk().people.crop, fid) if ID.fullmatch(fid) else None
        if data is None:
            raise HTTPException(status_code=404)
        return Response(data, media_type="image/jpeg", headers=PICTURE)

    @router.post("/people/{verb}")
    async def people_change(verb: str, request: Request) -> dict:
        who = person(request, "people.manage", write=True)
        b, s = await body(request), desk()

        def run() -> dict:
            if verb == "switch":
                if b.get("on") is True and not s.intake.faces.installed:
                    raise StudioError("The face model isn't installed: python -m app.identity.face_models")
                s.people.switch(b.get("on") is True)
                return {"grouping": s.people.grouping}
            name = str(b.get("name") or "")
            changed = s.people.name_faces([str(f) for f in b.get("faces") or []][:500], name) if verb == "name" \
                else s.people.forget(name)
            for pid in changed:
                s.lib.file_away(pid)
            for e in {(s.lib.photo(p) or {}).get("event") for p in changed} - {None}:
                s.lib.write_index(e)
            return {"changed": len(changed)}
        if verb not in ("switch", "name", "forget"):
            raise HTTPException(status_code=404)
        out = await aside(run)
        state.org.audit.record(who, f"photo.people.{verb}", "library", "done", "")
        moved()
        return out

    # -- drafts ----------
    @router.get("/drafts")
    async def drafts(request: Request) -> dict:
        who = person(request, "posts.view")
        return {"drafts": await on_org(lambda: [draft_view(d, who) for d in desk().studio.drafts(120)])}

    @router.post("/drafts")
    async def new_draft(request: Request) -> dict:
        who = person(request, "posts.draft", write=True)
        b = await body(request)
        known = {"brief", "kind", "channel", "event", "headline", "second", "detail", "caption", "ground", "layout",
                 "format"}
        args = {k: str(b[k])[:4000] for k in known if b.get(k)}
        picked = b.get("photos")
        if picked is not None and (not isinstance(picked, list) or not all(isinstance(p, str) for p in picked)):
            raise HTTPException(status_code=400, detail="photos should be a list of ids.")
        count = b.get("count") if isinstance(b.get("count"), int) else 0
        d = await aside(lambda: desk().studio.create(who, photos=picked, count=count, **args))
        moved()
        return await on_org(draft_view, d, who)

    @router.post("/drafts/{did}")
    async def edit_draft(did: str, request: Request) -> dict:
        who = maker(request, did)
        b, s = await body(request), desk()

        def run() -> dict:
            d = s.studio.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            if not s.stage(d)["can_edit"]:
                raise StudioError("It has been sent. Take it back first, then change it.")
            if d["request"]:                         # rejected or sent back: the new version is a new request
                d = s.take_back(who, did)
            return draft_view(s.studio.edit(did, b, who), who)
        return await on_org(run)

    @router.post("/drafts/{did}/versions/{rev}")
    async def go_back(did: str, rev: int, request: Request) -> dict:
        who = person(request, "posts.draft", write=True)
        s = desk()

        def run() -> dict:
            d = s.studio.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            if not s.stage(d)["can_edit"]:
                raise StudioError("It has been sent. Take it back first, then change it.")
            if d["request"]:
                s.take_back(who, did)
            return draft_view(s.studio.restore(did, rev), who)
        return await on_org(run)

    @router.post("/drafts/{did}/review")
    async def review(did: str, request: Request) -> dict:
        who = person(request, "posts.view", write=True)
        b, s = await body(request), desk()
        always = b.get("always") is True
        if not (can(who, "decisions.founder") or (not always and can(who, "posts.approve_routine"))):
            raise HTTPException(status_code=403, detail="Only the founder can set a rule for every post." if always else
                                "Only someone who approves posts can review them here.")
        score = b.get("score")
        if score is not None and (isinstance(score, bool) or not isinstance(score, int)):
            raise HTTPException(status_code=400, detail="The score is a whole number from 0 to 10.")
        learned = await aside(lambda: s.review(who, did, verdict=str(b.get("verdict") or ""), score=score,
                                               always=always, words=str(b.get("words") or ""),
                                               about=str(b.get("about") or "")))
        moved()
        return dict(await on_org(lambda: draft_view(s.studio.draft(did), who)), learned=learned)

    # -- a person's own finished designs (ADR-0034) ----------
    def uploader(request: Request) -> str:
        who = person(request, "posts.view", write=True)
        if not uploads(who):
            raise HTTPException(status_code=403, detail="You can't upload designs. Ask for the designer role.")
        return who

    @router.put("/own/upload")
    async def own_upload(request: Request, name: str) -> dict:
        who, s = uploader(request), desk()
        name = Path(name.replace("\\", "/")).name[:200]
        kind = own.kind_of(name)
        if kind is None:
            raise HTTPException(status_code=415, detail=f"{name}: use a PNG, JPG, WEBP or HEIC picture, or an MP4 or "
                                                        "MOV video")
        path = s.intake.waiting_file(name)
        await save_to(request, path, name, own.MAX_IMAGE if kind == "image" else own.MAX_VIDEO)
        try:
            return await asyncio.to_thread(s.studio.own.receive, path, name, who)
        except own.NotUsable as exc:
            raise HTTPException(status_code=415, detail=f"{name}: {exc}") from exc

    @router.post("/own")
    async def own_draft(request: Request) -> dict:
        who = uploader(request)
        b = await body(request)
        words = {"title": "", **{k: str(b[k])[:4000] for k in ("title", "caption", "channel", "post_at") if b.get(k)}}
        d = await aside(lambda: desk().studio.own.create(who, files=b.get("files"), **words))
        moved()
        return await on_org(draft_view, d, who)

    @router.post("/own/{did}/faces")
    async def own_faces(did: str, request: Request) -> dict:
        who = maker(request, did)
        b = await body(request)
        say = str(b.get("say") or "")
        if say == "allowed":    # records a permission; "not_faces" is only the maker's word, so the approver looks
            _require_perm(state, who, "people.manage")
            need_strong("showing faces in a design")
        if say != "hide" and b.get("confirm") is not True:
            raise HTTPException(status_code=400, detail="Confirm it first.")
        await on_org(state.org.post_plan.faces, who, did, say)
        moved()
        return await on_org(lambda: draft_view(desk().studio.draft(did), who))

    # -- one schedule for every post ----------
    @router.get("/schedule")
    async def schedule(request: Request) -> dict:
        who = person(request, "posts.view")
        desk()
        return {"posts": await on_org(state.org.post_plan.coming, who)}

    @router.post("/posts/{rid}/when")
    async def move_post(rid: str, request: Request) -> dict:
        who = person(request, "posts.view", write=True)
        b = await body(request)
        said = await on_org(state.org.post_plan.move, who, rid, str(b.get("at") or ""))
        moved()
        return {"said": said}

    # -- designs, and what has been learned ----------
    @router.get("/designs")
    async def designs(request: Request) -> dict:
        person(request, "posts.view")
        return await aside(desk().designs)

    @router.post("/designs")
    async def judge(request: Request) -> dict:
        who = person(request, "decisions.founder", write=True)
        b, s = await body(request), desk()
        ids = b.get("ids")
        if not isinstance(ids, list) or not 0 < len(ids) <= 60 or not all(isinstance(i, str) for i in ids) \
                or not isinstance(b.get("keep"), bool):
            raise HTTPException(status_code=400, detail="Pick the designs, and whether to keep or drop them.")
        n = await aside(lambda: s.judge(list(dict.fromkeys(ids)), b["keep"], str(b.get("words") or "")))
        state.org.audit.record(who, "studio.designs", ",".join(ids)[:200], "kept" if b["keep"] else "dropped", "")
        moved()
        return {"changed": n}

    @router.post("/designs/settle")
    async def settle(request: Request) -> dict:
        who = person(request, "decisions.founder", write=True)
        b, s = await body(request), desk()
        if not isinstance(b.get("keep"), bool):
            raise HTTPException(status_code=400, detail="Pick which one holds.")
        await aside(lambda: s.settle(str(b.get("about") or ""), b["keep"], str(b.get("words") or "")))
        state.org.audit.record(who, "studio.settled", str(b.get("about"))[:80], "kept" if b["keep"] else "dropped", "")
        moved()
        return {"ok": True}

    @router.post("/drafts/{did}/{verb}")
    async def act(did: str, verb: str, request: Request) -> dict:
        who = maker(request, did)
        s = desk()

        def run() -> dict:
            said = ""
            d = s.studio.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            if verb == "submit":
                said = s.submit(who, did)
            elif verb == "back":
                s.take_back(who, did)
            elif verb == "delete":
                s.delete(who, did)
                return {"deleted": True}
            elif verb == "design":
                s.redesign(did)
            elif verb == "options":
                if not s.stage(d)["can_edit"]:
                    raise StudioError("Take it back from approval first.")
                s.studio.try_designs(did)
            elif verb == "another":
                if not s.stage(d)["can_edit"]:
                    raise StudioError("Take it back from approval first.")
                if d["request"]:
                    s.take_back(who, did)
                s.studio.another(did)
            else:
                raise HTTPException(status_code=404)
            return dict(draft_view(s.studio.draft(did), who), said=said)
        out = await on_org(run)
        moved()
        state.deliver()
        return out

    @router.get("/boards/{path:path}")
    async def board(path: str, request: Request) -> FileResponse:
        person(request, "posts.view")
        root = desk().studio.boards.resolve()
        f = (root / path).resolve()
        if root not in f.parents or not f.is_file() or f.suffix not in (".jpg", ".mp4"):
            raise HTTPException(status_code=404)
        return FileResponse(f, media_type="image/jpeg" if f.suffix == ".jpg" else "video/mp4", headers=PICTURE)

    return router


async def _say(work):
    """What a person can fix is said to them as it is."""
    try:
        return await work
    except StudioError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _ids(b: dict) -> list[str]:
    ids = b.get("ids")
    if not isinstance(ids, list) or not 0 < len(ids) <= 1000 \
            or not all(isinstance(i, str) and ID.fullmatch(i) for i in ids):
        raise HTTPException(status_code=400, detail="Pick between 1 and 1000 photos.")
    return ids


def _words(value) -> list[str]:
    if not isinstance(value, list):
        raise StudioError("Labels should be a list.")
    clean = (re.sub(r"\s+", " ", re.sub(r"[<>\"\x00-\x1f]", "", str(v))).strip()[:60] for v in value)
    return list(dict.fromkeys(w for w in clean if w))[:30]


def _label(s, ids: list[str], b: dict) -> int:
    changes: dict = {}
    if "event" in b:
        if s.lib.event(b["event"]) is None:
            raise StudioError("That event isn't in the library.")
        changes["event"] = b["event"]
    for k in ("tags", "people"):
        if k in b:
            changes[k] = _words(b[k])
    if "category" in b:
        changes["category"] = " ".join(_words([b["category"]]))
    if "caption" in b:
        changes["caption"] = re.sub(r"\s+", " ", str(b["caption"])).strip()[:400]
    if "favourite" in b:
        changes["favourite"] = int(b["favourite"] is True)
    if "day" in b:
        try:
            datetime.strptime(str(b["day"]), "%Y-%m-%d")
        except ValueError as exc:
            raise StudioError("The day should look like 2026-12-05.") from exc
    more = _words(b.get("add_tags") or [])
    n, events = 0, set()
    for pid in ids:
        p = s.lib.photo(pid)
        if p is None or p["status"] in ("waiting", "failed"):
            continue
        mine = dict(changes, touched=1)
        if more:
            mine["tags"] = list(dict.fromkeys([*mine.get("tags", p["tags"]), *more]))[:30]
        if "day" in b:
            mine.update(taken=f"{b['day']}{(p['taken'] or '')[10:] or 'T12:00:00'}", taken_from="you")
        events |= {p["event"], mine.get("event")}
        s.lib.update(pid, **mine)
        s.lib.file_away(pid)
        n += 1
    for e in events - {None}:
        s.lib.write_index(e)
    return n
