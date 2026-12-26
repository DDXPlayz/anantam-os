"""A local preview server for the sign-in flows, for the browser check in tests/e2e/auth_flow.js.

  python -m tests.e2e.auth_preview 8765

Synthetic data only. The face engine here is a stand-in that pretends every camera frame shows the same
person turning their head the way the server asked (it notes the challenge), because the cloud
browser has no real face to film. The real engine (OpenCV YuNet + SFace) is used everywhere else.
Prints a one-time founder setup link.
"""
from __future__ import annotations

import os
import sys
import tempfile

import uvicorn

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.dashboard.auth import DashboardAuth
from app.identity.face import Observation
from app.wiring import build_org
from tests.test_e2e_loop import ENV


class PreviewFaceEngine:
    name = "preview-stand-in"
    available = True

    def __init__(self):
        self.i = 0
        self.steps = ["left", "right"]

    def watch(self, face):
        """The server spends a challenge before it looks at the frames, so note its steps as it is taken."""
        take = face._take

        def taken(token, kind):
            out = take(token, kind)
            self.steps, self.i = out[0], 0
            return out
        face._take = taken

    def analyze(self, image: bytes):
        import numpy as np
        steps = self.steps
        first = 0.35 if steps[0] == "left" else -0.35
        script = [0, 0, first, first, first, first, 0, -first, -first, -first, -first, 0]
        yaw = script[self.i % 12]
        self.i += 1
        eye, cx = 60.0, 320.0
        o = Observation((cx - 100, 100, 200, 220), (cx - eye / 2, 180), (cx + eye / 2, 180), (cx + yaw * eye, 220),
                        0.99, 640.0)
        v = np.random.default_rng(42).normal(size=128) + np.random.default_rng(self.i).normal(scale=0.03, size=128)
        o.embedding = (v / np.linalg.norm(v)).astype(np.float32)
        return [o]


def main(port: int) -> None:
    os.environ.setdefault("DASHBOARD_SECRET", "preview-only-secret")
    os.environ.setdefault("AOS_SCHEDULER", "0")
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    org = build_org(Settings(), env=env)
    engine = PreviewFaceEngine()
    base = f"http://localhost:{port}"
    state = AppState(Secrets(), org.dispatcher, outbox=org.outbox, auth=DashboardAuth("preview-only-secret"),
                     org=org, base_url=base, face_engine=engine)
    app = create_app(state)
    engine.watch(state.face)
    founder = (org.founders() or ["dhruva"])[0]
    code = state.identity.founder_setup(founder, founder.title())
    print(f"SETUP {base}/login?invite={code}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
