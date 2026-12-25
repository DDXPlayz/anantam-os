"""A face check can be fooled, so it never approves, resumes or hands out access by itself (ADR-0023)."""
import base64
import unittest

from app.gate.outbound import OutboundAction
from app.identity.service import STRONG_WINDOW
from app.workflows.approvals import ApprovalStatus
from tests import test_identity_api as api
from tests.identity_fakes import frames, person_vector, turn


class FaceSession(api.Base):
    def setUp(self):
        super().setUp()
        self.login(self.c, trust_device=True)
        who, me = person_vector(1), self.c

        def shots(ch):
            return [base64.b64encode(f).decode() for f in frames(who, turn(ch["steps"]))]
        ch = me.post("/api/v1/auth/face/enroll/begin", headers=self.h()).json()
        r = me.post("/api/v1/auth/face/enroll/finish", headers=self.h(),
                    json={"token": ch["token"], "frames": shots(ch), "consent": True})
        self.assertEqual(r.status_code, 200, r.text)
        ch = me.post("/api/v1/auth/face/begin").json()
        r = me.post("/api/v1/auth/face/finish", json={"token": ch["token"], "frames": shots(ch)})
        self.assertEqual(r.status_code, 200, r.text)
        self.csrf = me.get("/api/v1/auth/me").json()["csrf"]
        self.r = self.org.desk.submit(OutboundAction("post", "instagram", tier=2), "A caption", "ai:social").request

    def confirm(self):
        r = self.c.post("/api/v1/auth/confirm/password", headers=self.h(), json={"password": api.PW})
        self.assertEqual(r.status_code, 200, r.text)

    def talk(self, text):
        return self.c.post("/dashboard/talk", headers=self.h(), json={"text": text})

    def test_approving_waits_for_a_passkey_or_password(self):
        url = f"/api/v1/live/approvals/{self.r.id}/approve"
        r = self.c.post(url, headers=self.h())
        self.assertEqual(r.status_code, 428)
        self.assertIn("passkey or password", r.json()["detail"])
        self.assertIs(self.r.status, ApprovalStatus.PENDING)
        self.confirm()
        self.assertEqual(self.c.post(url, headers=self.h()).status_code, 200)
        self.assertIs(self.r.status, ApprovalStatus.APPROVED)

    def test_the_confirmation_wears_off(self):
        self.confirm()
        now = self.state.identity.clock()
        self.state.identity.clock = lambda: now + STRONG_WINDOW + 5
        self.assertEqual(self.c.post(f"/api/v1/live/approvals/{self.r.id}/approve", headers=self.h()).status_code, 428)

    def test_stopping_things_never_waits(self):
        self.assertEqual(self.c.post(f"/api/v1/live/approvals/{self.r.id}/reject", headers=self.h()).status_code, 200)
        self.assertEqual(self.talk("pause everything").status_code, 200)
        self.assertTrue(self.org.gate.kill_switches)

    def test_typed_commands_that_matter(self):
        for text in ("resume", "team add: Eve | telegram:666 | co_founder", "acting founder: Eve until 30/12",
                     "new account: Eve | volunteer", "give meera: handle leads", "consent: last session | social",
                     "delete photos: last session", "dashboard"):
            self.assertEqual(self.talk(text).status_code, 428, text)
        self.assertNotIn("eve", self.org.dispatcher.team.values())
        for text in ("status", "remind me to call Priya tomorrow at 5pm", "give me honest feedback"):
            self.assertEqual(self.talk(text).status_code, 200, text)

    def test_the_spoken_review_repeats_after_confirming(self):
        self.talk("approvals")
        self.assertEqual(self.talk("approved").status_code, 428)
        self.confirm()
        self.assertEqual(self.talk("approved").status_code, 200)
        self.assertIs(self.r.status, ApprovalStatus.APPROVED)

    def test_downloads_and_new_members(self):
        self.assertEqual(self.c.get("/dashboard/export/leads.csv").status_code, 428)
        r = self.c.post("/api/v1/team/members", headers=self.h(),
                        json={"person_id": "eve", "role_template": "co_founder"})
        self.assertEqual(r.status_code, 428, r.text)

    def test_the_classic_page_explains(self):
        r = self.c.post(f"/dashboard/approvals/{self.r.id}/approve", data={"csrf": self.csrf},
                        headers={"accept": "text/html"})
        self.assertEqual(r.status_code, 428)
        self.assertIn("/login", r.text)
        self.assertIs(self.r.status, ApprovalStatus.PENDING)

    def test_a_password_session_and_chat_are_as_before(self):
        c = self.client()
        self.login(c)
        now = self.state.identity.clock()
        self.state.identity.clock = lambda: now + STRONG_WINDOW + 5       # long signed in, but not with a face
        self.assertEqual(c.post(f"/api/v1/live/approvals/{self.r.id}/approve", headers=self.h()).status_code, 200)


if __name__ == "__main__":
    unittest.main()
