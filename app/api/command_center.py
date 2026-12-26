"""Thin, non-invasive FastAPI router for the A.R.T.H.U.R. Command Center.

From the redesign kit (5 Dec 2026), kept as written. Changes for the real server (ADR-0009): approvals use the desk's
own per-item permission (the kit named a "posts.approve" that doesn't exist), the autonomy and team routes act through
the real Autonomy and AccessControl, and the page's scripts and fonts are served from /api/v1/ui/vendor/ instead of
outside CDNs. The page's data comes from /api/v1/live (app/api/live.py).

Coexists safely with ongoing Claude Opus backend development:
- Mount with ONE line in app/api/main.py:
      from app.api.command_center import build_command_center_router
      app.include_router(build_command_center_router(state, talk))
- Never replaces Dispatcher, Router, Gate, ApprovalDesk, AccessControl, or Autonomy.
- Reuses existing `aos_session` HMAC cookie + `X-CSRF` validation from app/dashboard/auth.py.
"""

from __future__ import annotations

import asyncio
import hmac
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.access.permissions import TEMPLATES
from app.dashboard.auth import csrf_for, verify_session
from app.identity.assurance import need_strong


class ApprovalActionPayload(BaseModel):
    action: Literal["approve", "approve_faces_checked", "reject", "changes"]
    note: str = Field(default="", max_length=1000)


class AutonomyUpdatePayload(BaseModel):
    standing_grant: bool | None = None
    paused: bool | None = None


class TeamInvitePayload(BaseModel):
    person_id: str = Field(..., min_length=2, max_length=64)
    role_template: str


class SocialPostRequestPayload(BaseModel):
    campaign: str = Field("", max_length=120)
    platform: Literal["Instagram", "LinkedIn", "X"]         # the channels the social department writes for
    brief: str = Field(..., min_length=5, max_length=2000)


def _person(state: Any, cookie: str) -> str | None:
    auth = getattr(state, "auth", None)
    if auth is not None:                      # server-side sessions (app/identity) when the app is built
        return auth.person_from_session(cookie)
    return verify_session(cookie, getattr(state, "dashboard_secret", "") or "")


def _require_operator(request: Request, state: Any, check_csrf: bool = False) -> str:
    cookie = request.cookies.get("aos_session", "")
    secret = getattr(state, "dashboard_secret", "") or ""
    person = _person(state, cookie)
    if not person:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if check_csrf:
        supplied = request.headers.get("X-CSRF", "")
        if not supplied or not hmac.compare_digest(supplied, csrf_for(cookie, secret)):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
    return person


def _require_perm(state: Any, person: str, perm: str) -> None:
    access = getattr(state, "access", None)
    if access is not None and not access.can(person, perm):
        raise HTTPException(status_code=403, detail=f"Missing permission: {perm}")


VENDOR = Path(__file__).resolve().parent.parent / "dashboard" / "vendor"
VENDOR_FILES = {"fonts.css", "tailwind.css", "tailwind.mobile.css", "three.min.js", "lucide.min.js"}
VENDOR_TYPES = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}
PAGE_CSP = ("default-src 'self'; img-src 'self' data: blob:; font-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; connect-src 'self'; media-src 'self' blob: mediastream:; "
            "frame-ancestors 'none'; base-uri 'none'")


def build_command_center_router(state: Any, talk: Any, ui_html_path: Path | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["command-center"])

    @router.get("/ui", response_class=HTMLResponse)
    async def serve_command_center(request: Request) -> HTMLResponse:
        browser = "text/html" in request.headers.get("accept", "")
        if browser and not _person(state, request.cookies.get("aos_session", "")):
            return RedirectResponse("/login?next=/api/v1/ui", status_code=303)
        _require_operator(request, state)
        html_file = ui_html_path or Path(__file__).resolve().parent.parent / "dashboard" / "arthur-command-center.html"
        if not html_file.exists():
            raise HTTPException(status_code=404, detail="Command Center bundle not found")
        return HTMLResponse(
            content=html_file.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Content-Security-Policy": PAGE_CSP},
        )

    @router.get("/ui/social-studio.js")
    async def studio_script(request: Request) -> FileResponse:
        """The Social Studio, shared by the command center and the phone app (ADR-0018)."""
        _require_operator(request, state)
        return FileResponse(VENDOR.parent / "social-studio.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache"})

    @router.get("/ui/vendor/{name:path}")
    async def vendor_asset(name: str, request: Request) -> FileResponse:
        """The page's libraries and fonts, served from here so nothing loads from outside."""
        _require_operator(request, state)
        path = (VENDOR / name).resolve()
        served = name in VENDOR_FILES or (name.startswith("fonts/") and path.suffix == ".woff2")
        if not served or VENDOR not in path.parents or not path.is_file() or path.suffix not in VENDOR_TYPES:
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type=VENDOR_TYPES[path.suffix],
                            headers={"Cache-Control": "private, max-age=86400"})

    @router.post("/approvals/{request_id}/action")
    async def approval_action(request_id: str, body: ApprovalActionPayload, request: Request) -> dict[str, Any]:
        person = _require_operator(request, state, check_csrf=True)
        desk = getattr(state, "approvals", None)       # the desk checks each item's own permission
        if desk is None:
            raise HTTPException(status_code=503, detail="ApprovalDesk unavailable")

        if request_id not in desk.requests:
            raise HTTPException(status_code=404, detail="No such request")

        def _mutate() -> dict[str, Any]:
            if body.action in ("approve", "approve_faces_checked"):
                reply = desk.approve(request_id, person, faces_checked=body.action == "approve_faces_checked")
            elif body.action == "reject":
                reply = desk.reject(request_id, person, reason=body.note)
            else:
                reply = desk.request_changes(request_id, person, note=body.note)
            state.deliver()
            return {"request_id": request_id, "action": body.action, "by": person, "reply": reply,
                    "status": desk.requests[request_id].status.value}

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(state.executor, _mutate)
        return result

    @router.post("/social/posts")
    async def request_social_post(body: SocialPostRequestPayload, request: Request) -> dict[str, Any]:
        person = _require_operator(request, state, check_csrf=True)
        _require_perm(state, person, "posts.draft")
        # The same words the founder would say in chat, so the post-request handler takes it: "make a linkedin post
        # about ...". A campaign name is context for the writer, never part of the caption.
        topic = " ".join(body.brief.split())
        if body.campaign.strip():
            topic += f" (part of the {body.campaign.strip()} campaign)"
        prompt = f"make a {body.platform.lower()} post about {topic}"

        res = await state.run_for(person, talk.handle, state, person, prompt)
        return {"ok": True, "reply": res}

    @router.patch("/autonomy/lanes/{lane_id}")
    async def update_autonomy_lane(lane_id: str, body: AutonomyUpdatePayload, request: Request) -> dict[str, Any]:
        person = _require_operator(request, state, check_csrf=True)
        _require_perm(state, person, "decisions.founder")
        org = getattr(state, "org", None)
        auto = getattr(org, "autonomy", None) if org is not None else None
        if auto is None:
            raise HTTPException(status_code=503, detail="Autonomy unavailable")
        from app.workflows.autonomy import LANE_LABEL, THRESHOLD
        if lane_id not in LANE_LABEL:
            raise HTTPException(status_code=404, detail="Unknown lane")

        def _apply() -> str:
            # Taking a lane back is always allowed. Handing one over only happens through the approval card that
            # A.R.T.H.U.R. offers after THRESHOLD clean approvals in a row (ADR-0005), so it can't skip that step.
            if body.standing_grant is False or body.paused is True:
                return " ".join(talk.handle(state, person, f"manual {lane_id}").get("messages", []))
            if body.standing_grant is True and lane_id not in auto.grants:
                offer = next((rid for rid, ln in auto.asked.items() if ln == lane_id
                              and rid in state.approvals.requests
                              and state.approvals.requests[rid].status.value == "pending"), None)
                if offer is None:
                    return (f"I offer this after {THRESHOLD} approvals in a row without changes "
                            f"({auto.streak.get(lane_id, 0)} so far).")
                reply = state.approvals.approve(offer, person) or ""
                state.deliver()
                return reply
            return "Nothing to change."

        message = await state.run_for(person, _apply)
        payload = {"lane_id": lane_id, "standing_grant": lane_id in auto.grants, "paused": lane_id not in auto.grants,
                   "by": person, "message": message}
        return {"ok": True, **payload}

    @router.post("/team/members")
    async def invite_member(body: TeamInvitePayload, request: Request) -> dict[str, Any]:
        person = _require_operator(request, state, check_csrf=True)
        _require_perm(state, person, "people.manage")
        need_strong("giving someone access")
        if body.role_template not in TEMPLATES:
            raise HTTPException(status_code=400, detail="Unknown role template")

        def _grant() -> None:
            state.access.apply_template(body.person_id, body.role_template, granted_by=person)
            org = getattr(state, "org", None)
            if org is not None:
                org.audit.record(person, "team.role", body.person_id, "ok", body.role_template)
                org.save_state()

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(state.executor, _grant)
        return {"ok": True, "person_id": body.person_id, "role_template": body.role_template}

    return router
