"""The notch pop-up for the Arthur desktop app (ADR-0014).

  GET /api/v1/desktop/notch     the pop-up page the tray app shows when Arthur is called

Served by the app so it shares the sign-in cookie and CSRF token with the command center: the command it sends
goes to /dashboard/talk/voice and the reply is spoken through /api/v1/live/voice/speak, the same paths as the
command center, so the gate, router and permission checks are unchanged. The page holds no data of its own.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.api.command_center import PAGE_CSP

NOTCH = Path(__file__).resolve().parent.parent / "dashboard" / "arthur-notch.html"


def build_desktop_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/desktop", tags=["desktop"])

    @router.get("/notch", response_class=HTMLResponse)
    def notch() -> HTMLResponse:
        return HTMLResponse(NOTCH.read_text(encoding="utf-8"),
                            headers={"Cache-Control": "no-store", "Content-Security-Policy": PAGE_CSP})

    return router
