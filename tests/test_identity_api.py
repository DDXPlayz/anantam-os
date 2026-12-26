"""The sign-in page and /api/v1/auth/* through the real app (ADR-0012)."""
import base64
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.dashboard.auth import COOKIE, DashboardAuth
from app.wiring import build_org
from tests.identity_fakes import FakeFaceEngine, SoftPasskey, frames, person_vector, turn
from tests.test_e2e_loop import ENV, FakeSender

PW = "correct horse battery staple"
BASE = "https://testserver"


class Base(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.state = AppState(Secrets("tg", "wa", "app"), self.org.dispatcher, outbox=self.org.outbox,
                              auth=DashboardAuth("dash-secret"), org=self.org, base_url=BASE,
                              face_engine=FakeFaceEngine())
        self.app = create_app(self.state)
        self.c = TestClient(self.app, base_url=BASE)
        self.state.identity.bootstrap_founder("dhruva", "Dhruva", PW)
        self.csrf = ""

    def client(self):
        return TestClient(self.app, base_url=BASE)

    def login(self, c, account="dhruva", password=PW, **extra):
        r = c.post("/api/v1/auth/password", json=dict(account=account, password=password, **extra))
        if r.status_code == 200:
            self.csrf = r.json()["csrf"]
        return r

    def h(self):
        return {"X-CSRF": self.csrf}


class TestPage(Base):
    def test_login_page_is_public_and_self_contained(self):
        r = self.client().get("/login")
        self.assertEqual(r.status_code, 200)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertNotIn("https://", r.text.split("<script")[0].replace("https://github.com", ""))
        self.assertEqual(self.client().get("/login/vendor/fonts.css").status_code, 200)
        self.assertEqual(self.client().get("/login/vendor/three.min.js").status_code, 404)
        self.assertEqual(self.client().get("/login/vendor/../../config.py").status_code, 404)

    def test_command_center_sends_browsers_to_login(self):
        r = self.client().get("/api/v1/ui", headers={"accept": "text/html"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith("/login"))

    def test_status(self):
        s = self.client().get("/api/v1/auth/status").json()
        self.assertTrue(s["accounts_exist"])
        self.assertTrue(s["methods"]["face"])
        self.assertFalse(s["device"]["trusted"])
        self.assertIsNone(s["signed_in"])


class TestPasswordFlow(Base):
    def test_sign_in_use_and_sign_out(self):
        r = self.login(self.c)
        self.assertEqual(r.status_code, 200)
        self.assertIn("httponly", r.headers["set-cookie"].lower())
        self.assertEqual(self.c.get("/api/v1/ui").status_code, 200)
        me = self.c.get("/api/v1/auth/me").json()
        self.assertEqual(me["account"]["role"], "founder")
        self.assertTrue(me["session"]["strong"])
        self.assertEqual(self.c.post("/api/v1/auth/logout").status_code, 403)          # no CSRF
        self.assertEqual(self.c.post("/api/v1/auth/logout", headers=self.h()).status_code, 200)
        self.assertEqual(self.c.get("/api/v1/live/state").status_code, 401)

    def test_wrong_password_and_cross_site(self):
        self.assertEqual(self.login(self.c, password="not the right one").status_code, 401)
        r = self.c.post("/api/v1/auth/password", json={"account": "dhruva", "password": PW},
                        headers={"origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_server_side_session_revocation(self):
        self.login(other := self.client())
        self.login(self.c)
        self.c.post("/api/v1/auth/sessions/signout-others", headers=self.h())
        self.assertEqual(other.get("/api/v1/live/state").status_code, 401)
        self.assertEqual(self.c.get("/api/v1/live/state").status_code, 200)

    def test_recovery_codes_reset_password(self):
        self.login(self.c)
        codes = self.c.post("/api/v1/auth/recovery-codes", headers=self.h()).json()["codes"]
        c2 = self.client()
        r = c2.post("/api/v1/auth/recover", json={"account": "dhruva", "code": codes[0],
                                                   "password": "fresh river lantern nine"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.get("/api/v1/live/state").status_code, 401)         # old session ended
        self.assertEqual(self.login(self.client(), password="fresh river lantern nine").status_code, 200)


class TestPeople(Base):
    def test_invite_accept_and_access(self):
        self.login(self.c)
        r = self.c.post("/api/v1/auth/accounts", headers=self.h(),
                        json={"account": "asha", "name": "Asha", "role": "social_media_lead"})
        self.assertEqual(r.status_code, 200, r.text)
        link = r.json()["invite_link"]
        code = link.split("invite=")[1]
        asha = self.client()
        self.assertEqual(asha.get(f"/api/v1/auth/invite/{code}").json()["role"], "social_media_lead")
        r = asha.post("/api/v1/auth/invite/accept", json={"code": code, "password": "rainy mango orchard twelve"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()["recovery_codes"]), 10)
        self.assertTrue(self.org.access.can("asha", "posts.approve_routine"))
        self.assertFalse(self.org.access.can("asha", "people.manage"))
        # Asha may not manage people.
        acsrf = r.json()["csrf"]
        r = asha.post("/api/v1/auth/accounts", headers={"X-CSRF": acsrf},
                      json={"account": "xy", "name": "X", "role": "volunteer"})
        self.assertEqual(r.status_code, 403)
        # The founder changes Asha's access; the access table follows.
        r = self.c.patch("/api/v1/auth/accounts/asha", headers=self.h(), json={"grants": ["leads.view"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(self.org.access.can("asha", "leads.view"))
        r = self.c.patch("/api/v1/auth/accounts/asha", headers=self.h(), json={"active": False})
        self.assertEqual(asha.get("/api/v1/live/state").status_code, 401)
        self.assertFalse(self.org.access.can("asha", "posts.view"))
        listed = self.c.get("/api/v1/auth/accounts").json()
        self.assertIn("asha", [a["id"] for a in listed["accounts"]])
        self.assertNotIn("founder", listed["roles"])
        audit = self.c.get("/api/v1/auth/audit").json()["entries"]
        self.assertIn("account.invite", [e["action"] for e in audit])

    def test_weak_session_must_confirm(self):
        cookie = self.state.auth.make_session("dhruva")                 # the chat link: not strong
        c = self.client()
        c.cookies.set(COOKIE, cookie)
        csrf = c.get("/api/v1/auth/me").json()["csrf"]
        r = c.post("/api/v1/auth/accounts", headers={"X-CSRF": csrf},
                   json={"account": "asha", "name": "Asha", "role": "volunteer"})
        self.assertEqual(r.status_code, 428)
        self.assertEqual(c.post("/api/v1/auth/confirm/password", headers={"X-CSRF": csrf},
                                json={"password": PW}).status_code, 200)
        r = c.post("/api/v1/auth/accounts", headers={"X-CSRF": csrf},
                   json={"account": "asha", "name": "Asha", "role": "volunteer"})
        self.assertEqual(r.status_code, 200)


class TestPasskeyApi(Base):
    def test_add_passkey_then_sign_in_with_it(self):
        self.login(self.c)
        key = SoftPasskey("testserver", BASE)
        reg = self.c.post("/api/v1/auth/passkeys/begin", headers=self.h()).json()
        r = self.c.post("/api/v1/auth/passkeys/finish", headers=self.h(),
                        json={"token": reg["token"], "credential": key.create(reg["options"]), "nickname": "iPhone"})
        self.assertEqual(r.status_code, 200, r.text)
        c = self.client()
        req = c.post("/api/v1/auth/passkey/begin").json()
        r = c.post("/api/v1/auth/passkey/finish", json={"token": req["token"], "credential": key.get(req["options"]),
                                                          "trust_device": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(c.get("/api/v1/auth/me").json()["session"]["method"], "passkey")
        self.assertTrue(c.get("/api/v1/auth/status").json()["device"]["trusted"])


class TestFaceApi(Base):
    def b64(self, fs):
        return [base64.b64encode(f).decode() for f in fs]

    def test_enrol_then_face_sign_in_on_trusted_device_only(self):
        me = person_vector(5)
        self.login(self.c, trust_device=True)
        ch = self.c.post("/api/v1/auth/face/enroll/begin", headers=self.h()).json()
        r = self.c.post("/api/v1/auth/face/enroll/finish", headers=self.h(),
                        json={"token": ch["token"], "frames": self.b64(frames(me, turn(ch["steps"]))), "consent": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.c.post("/api/v1/auth/logout", headers=self.h())
        # Same browser (trusted device): face works.
        ch = self.c.post("/api/v1/auth/face/begin").json()
        r = self.c.post("/api/v1/auth/face/finish",
                        json={"token": ch["token"], "frames": self.b64(frames(me, turn(ch["steps"])))})
        self.assertEqual(r.status_code, 200, r.text)
        me_now = self.c.get("/api/v1/auth/me").json()
        self.assertEqual(me_now["session"]["method"], "face")
        self.assertFalse(me_now["session"]["strong"])
        # Another browser: refused before any frame is looked at.
        self.assertEqual(self.client().post("/api/v1/auth/face/begin").status_code, 403)
        # Deleting the template needs no extra step and ends face sign-in.
        self.assertEqual(self.c.delete("/api/v1/auth/face", headers={"X-CSRF": me_now["csrf"]}).json()["ok"], True)
        self.assertIsNone(self.c.get("/api/v1/auth/me").json()["face"])


if __name__ == "__main__":
    unittest.main()
