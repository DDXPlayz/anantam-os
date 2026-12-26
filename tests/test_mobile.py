"""A.R.T.H.U.R. Mobile at /api/v1/mobile/ (ADR-0011): served, installable, signed in, nothing from outside, live data.

The browser flow (talk, voice, approve, away mode, kill switch at phone size) is tests/e2e/mobile_flow.js.
"""
import json
import re
import unittest
from pathlib import Path

from app.api import mobile
from app.dashboard.auth import COOKIE
from tests import test_voice_wake
from tests.test_command_center import Base

KIT = Path(__file__).resolve().parents[1] / "app" / "dashboard" / "arthur-command-center.html"


class TestMobilePage(Base):
    def anon(self):
        from fastapi.testclient import TestClient
        return TestClient(self.c.app, base_url="https://testserver", follow_redirects=False)

    def test_signed_out_goes_to_the_shared_sign_in(self):
        r = self.anon().get("/api/v1/mobile/")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/login?next=/api/v1/mobile/"))
        self.assertEqual(self.anon().get("/login").status_code, 200)

    def test_account_screens_use_the_shared_auth_api(self):
        page = self.c.get("/api/v1/mobile/").text
        self.assertIn('<script src="/login/auth-kit.js"></script>', page)
        self.assertIn('<script src="/api/v1/mobile/account.js"></script>', page)
        js = self.c.get("/api/v1/mobile/account.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("javascript", js.headers["content-type"])
        for url in ("/api/v1/auth/me", "/api/v1/auth/accounts", "/api/v1/auth/logout", "/api/v1/auth/face",
                    "/api/v1/auth/devices/trust", "faceCeremony", "passkeyAdd", "status !== 428"):
            self.assertIn(url, js.text)
        self.assertIsNone(re.search(r"https?://", js.text.split("*/", 1)[1]))
        self.assertEqual(self.c.get("/login/auth-kit.js").status_code, 200)

    def test_short_addresses_redirect(self):
        c = self.anon()
        for url in ("/mobile", "/api/v1/mobile"):
            r = c.get(url)
            self.assertEqual((r.status_code, r.headers["location"]), (307, "/api/v1/mobile/"), url)

    def test_page_loads_nothing_from_outside(self):
        r = self.c.get("/api/v1/mobile/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("A.R.T.H.U.R.", r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertIn("connect-src 'self'", r.headers["content-security-policy"])
        self.assertIsNone(re.search(r"(src|href)=\"https?://", r.text))
        for cdn in ("cdn.tailwindcss.com", "unpkg.com", "cdnjs.cloudflare.com", "fonts.googleapis.com"):
            self.assertNotIn(cdn, r.text)
        for name in re.findall(r"/api/v1/ui/vendor/([\w.]+)", r.text):
            self.assertEqual(self.c.get(f"/api/v1/ui/vendor/{name}").status_code, 200, name)
        self.assertEqual(self.anon().get("/api/v1/ui/vendor/tailwind.mobile.css").status_code, 401)

    def test_no_sample_data_and_wired_to_live_backend(self):
        page = self.c.get("/api/v1/mobile/").text
        for sample in ("Winter Robotics", "Ananya Sharma", "Rohan Verma", "NITI Aayog", "Ghaziabad",
                       "Ready to wire directly", "22:36 IST", "awaiting your go-ahead", "Piper", "'apr-1'", "'p-1'"):
            self.assertNotIn(sample, page)
        for url in ("/api/v1/live/state", "/api/v1/live/events", "/dashboard/talk", "/dashboard/talk/voice",
                    "/api/v1/live/approvals/", "/api/v1/live/away", "/api/v1/live/jobs/", "/api/v1/autonomy/lanes/",
                    "/api/v1/live/voice/engines", "/api/v1/live/voice/speak", "/api/v1/live/prefs"):
            self.assertIn(url, page)

    def test_design_kept(self):
        page = self.c.get("/api/v1/mobile/").text
        for part in ("mob-bottom-nav", "btn-floating-arthur", "arthur-sheet-root", "menu-sheet-root",
                     "detail-sheet-root", "mob-alert-strip", "hud-card", "MOBILE OS · v0.2", "ARTHUR · ANYWHERE",
                     "APPROVALS QUEUE", "SOCIAL STUDIO", "VOICE & AUTONOMY", "TEAM & RBAC", "GAZE / LOGIN",
                     "KILL SWITCH", "IcosahedronGeometry"):
            self.assertIn(part, page)
        css = self.c.get("/api/v1/ui/vendor/tailwind.mobile.css").text
        self.assertIn("225 29 56", css)            # the design's own crimson, #E11D38
        for cls in ("max-w-\\[430px\\]", "grid-cols-5", "line-clamp-2", "rounded-t-3xl", "bg-crimson\\/25"):
            self.assertIn(cls, css)

    def test_install_files_are_public_and_hold_no_data(self):
        c = self.anon()
        m = c.get("/api/v1/mobile/manifest.webmanifest")
        self.assertEqual(m.status_code, 200)
        man = json.loads(m.text)
        self.assertEqual((man["start_url"], man["scope"], man["display"]), ("/api/v1/mobile/",) * 2 + ("standalone",))
        for icon in man["icons"]:
            r = c.get(icon["src"])
            self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/png"), icon["src"])
            self.assertEqual(r.content[:4], b"\x89PNG")
        self.assertEqual(c.get("/api/v1/mobile/offline.html").status_code, 200)
        for bad in ("../auth.py", "secrets.png", "arthur-mobile.html", "mobile-account.js"):
            self.assertEqual(c.get(f"/api/v1/mobile/{bad}").status_code, 404, bad)

    def test_service_worker_never_stores_data(self):
        sw = self.anon().get("/api/v1/mobile/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertIn("javascript", sw.headers["content-type"])
        cached = re.search(r"addAll\(\[(.*?)\]\)", sw.text).group(1)
        self.assertEqual(cached, "OFFLINE, '/api/v1/mobile/icon-192.png'")     # the offline notice and an icon only
        self.assertNotIn("cache.put", sw.text)
        self.assertNotIn("/api/v1/live", sw.text)
        self.assertIn("mode !== 'navigate'", sw.text)

    def test_sign_in_link_can_return_to_the_phone_app(self):
        c = self.anon()
        r = c.get("/dashboard/login", params={"t": self.state.auth.issue_link_token("dhruva"), "next": "mobile"})
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/api/v1/mobile/"))
        self.assertIn(COOKIE, r.headers["set-cookie"])
        r = c.get("/dashboard/login", params={"t": self.state.auth.issue_link_token("dhruva"), "next": "https://evil.example"})
        self.assertEqual(r.headers["location"], "/dashboard")

    def test_classic_dashboard_links_the_phone_app(self):
        self.assertIn('href="/api/v1/mobile/"', self.c.get("/dashboard").text)


class TestMobileVoice(unittest.TestCase):
    """The phone uses the command center's own wake-word code, unchanged, so both answer to Arthur the same way."""

    def test_wake_code_same_as_command_center(self):
        kit = test_voice_wake._wake_js()
        orig = test_voice_wake.PAGE
        try:
            test_voice_wake.PAGE = Path(mobile.PAGE)
            phone = test_voice_wake._wake_js()
        finally:
            test_voice_wake.PAGE = orig
        self.assertEqual(phone, kit)
        self.assertIn("function detectWakePhrase", phone)

    @unittest.skipUnless(test_voice_wake.NODE, "node is not installed")
    def test_wake_word_on_the_phone_page(self):
        orig = test_voice_wake.PAGE
        try:
            test_voice_wake.PAGE = Path(mobile.PAGE)
            out = test_voice_wake.run([("detectWakePhrase", "good morning, Arthur"),
                                       ("detectWakePhrase", "another one"),
                                       ("stripWake", "hey Arthur, post about robots")])
        finally:
            test_voice_wake.PAGE = orig
        self.assertEqual([out[0]["matched"], out[1]["matched"], out[2]], [True, False, "post about robots"])


if __name__ == "__main__":
    unittest.main()
