"""A local preview server for the desktop notch check in tests/e2e/notch_flow.js (ADR-0014).

  python -m tests.e2e.notch_preview 8790 /tmp/notch/cookie

Synthetic data only. Speech-to-text is a stand-in that "hears" one fixed sentence, because the cloud browser has
no microphone; everything after that (the Dispatcher, the reply) is the real code. Writes a signed-in founder
session cookie to the given file.
"""
from __future__ import annotations

import os
import sys
import tempfile

import uvicorn

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.dashboard.auth import DashboardAuth
from app.router.policy import CallResult
from app.wiring import build_org
from tests.test_e2e_loop import ENV

HEARD = "what is waiting for me"


class HearsOneSentence:
    """Stands in for the router: speech-to-text hears one sentence; nothing else is routed."""
    routes: dict = {}
    queue: list = []

    def __init__(self, real=None):
        self.real = real

    @staticmethod
    def clock():
        from datetime import datetime, timezone
        return datetime.now(timezone.utc)

    def call(self, capability, *args, **kwargs):
        if capability == "transcribe":
            return CallResult("preview", "stand-in", HEARD)
        return self.real.call(capability, *args, **kwargs) if self.real is not None else None


def main(port: int, cookie_file: str) -> None:
    os.environ.setdefault("DASHBOARD_SECRET", "preview-only-secret")
    os.environ.setdefault("AOS_SCHEDULER", "0")
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    org = build_org(Settings(), env=env)
    auth = DashboardAuth("preview-only-secret")
    state = AppState(Secrets(), org.dispatcher, outbox=org.outbox, auth=auth, org=org,
                     base_url=f"http://127.0.0.1:{port}", router=HearsOneSentence(org.router))
    app = create_app(state)
    founder = (org.founders() or ["founder"])[0]
    with open(cookie_file, "w", encoding="utf-8") as f:
        f.write(auth.make_session(founder))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8790, sys.argv[2] if len(sys.argv) > 2 else "/tmp/notch-cookie")
