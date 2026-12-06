"""The founder's day on the command center: signing in with no chat linked, asking for a post, seeing what
happened to an approved post, and hand-off jobs with what to copy. Offline, synthetic data."""
import os
import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.dashboard.auth import COOKIE, DashboardAuth, csrf_token
from app.demo import build_demo
from app.gate.outbound import OutboundAction
from app.wiring import build_org
from tests.test_e2e_loop import FakeSender

PAGE = Path(__file__).resolve().parents[1] / "app" / "dashboard" / "arthur-command-center.html"


def client(env_extra: dict):
    env = {"AOS_NO_ROUTER": "1", "AOS_DB_PATH": os.path.join(tempfile.mkdtemp(), "a.db"), **env_extra}
    tg = FakeSender()
    org = build_org(Settings(), env=env, senders={"telegram": tg})
    state = AppState(Secrets("tg", "wa", "app"), org.dispatcher, outbox=org.outbox,
                     auth=DashboardAuth("dash-secret"), org=org)
    c = TestClient(create_app(state), base_url="https://testserver")
    return c, state, org, tg


def sign_in(c, state, person) -> str:
    cookie = state.auth.make_session(person)
    c.cookies.set(COOKIE, cookie)
    return csrf_token(state.auth, cookie)


class SignedInWithNoChatLinked(unittest.TestCase):
    """Tomorrow's local test: accounts exist, no Telegram or WhatsApp yet, no TEAM_IDS line."""

    def setUp(self):
        self.c, self.state, self.org, self.tg = client({"TEAM_ROLES": "dhruva=founder"})
        self.csrf = sign_in(self.c, self.state, "dhruva")

    def say(self, text):
        r = self.c.post("/dashboard/talk", json={"text": text}, headers={"X-CSRF": self.csrf})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_talking_works_without_team_ids(self):
        j = self.say("decided: we meet on Fridays")
        self.assertNotIn("team list", " ".join(j["messages"]))
        self.assertIn("decision", j["messages"][0])
        self.assertIn("Recorded", self.say("yes")["messages"][0])

    def test_the_stand_in_key_is_never_messaged(self):
        self.say("hi")
        self.assertIn("dashboard:dhruva", self.org.dispatcher.team)
        self.assertEqual(self.org.chat_ids("dhruva"), [])
        self.assertIsNone(self.org.message("dhruva", "hello"))
        self.assertEqual([m for m in self.org.outbox.messages if m.channel == "dashboard"], [])

    def test_a_linked_chat_is_used_once_it_exists(self):
        self.say("hi")
        self.org.dispatcher.team["telegram:100"] = "dhruva"
        self.assertEqual(self.org.chat_ids("dhruva"), [("telegram", "100")])
        from app.dashboard.talk import Talk
        self.assertEqual(Talk._chat(self.state, "dhruva"), "telegram:100")


class FirstLaunch(unittest.TestCase):
    def test_the_bare_address_opens_sign_in_then_the_command_center(self):
        c, state, _, _ = client({"TEAM_ROLES": "dhruva=founder"})
        r = c.get("/", follow_redirects=False)
        self.assertEqual(r.headers["location"], "/api/v1/ui")
        r = c.get("/api/v1/ui", headers={"Accept": "text/html"}, follow_redirects=False)
        self.assertTrue(r.headers["location"].startswith("/login"))


class SocialPostsFromThePage(unittest.TestCase):
    def setUp(self):
        app, self.state, self.org = build_demo()
        self.c = TestClient(app)
        self.c.get("/demo/dashboard", follow_redirects=False)
        page = self.c.get("/dashboard").text
        self.csrf = re.search(r'data-csrf="([0-9a-f]+)"', page).group(1)

    def post(self, url, body):
        return self.c.post(url, json=body, headers={"X-CSRF": self.csrf})

    def test_new_post_caption_has_no_campaign_label(self):
        before = {r.id for r in self.org.desk.pending()}
        r = self.post("/api/v1/social/posts", {"platform": "Instagram", "brief": "our robotics workshop at Sector 15"})
        self.assertEqual(r.status_code, 200, r.text)
        new = [x for x in self.org.desk.pending() if x.id not in before]
        self.assertEqual(len(new), 1)
        self.assertEqual(new[0].action.kind, "post")
        self.assertNotIn("Campaign", str(new[0].draft))
        self.assertNotIn("Command Center", str(new[0].draft))

    def test_linkedin_post_goes_to_linkedin(self):
        before = {r.id for r in self.org.desk.pending()}
        self.post("/api/v1/social/posts", {"platform": "LinkedIn", "brief": "our robotics workshop at Sector 15"})
        new = [x for x in self.org.desk.pending() if x.id not in before]
        self.assertEqual([x.action.channel for x in new], ["linkedin"])

    def test_channels_the_department_cannot_write_for_are_refused(self):
        r = self.post("/api/v1/social/posts", {"platform": "YouTube", "brief": "our robotics workshop"})
        self.assertEqual(r.status_code, 422)

    def test_an_approved_post_says_it_went_to_a_person_not_published(self):
        post = next(r for r in self.org.desk.pending() if r.action.kind == "post")
        self.post(f"/api/v1/approvals/{post.id}/action", {"action": "approve", "note": ""})
        picture = self.c.get("/api/v1/live/state").json()
        row = next(r for r in picture["requests"] if r["id"] == post.id)
        self.assertEqual((row["status"], row["published"]), ("approved", "by_hand"))
        job = next(j for j in picture["jobs"] if post.id in j["id"] or "Instagram" in j["title"])
        self.assertTrue(job["copy"] and job["copy"][0][1].strip())          # the caption to copy is there


class PageControls(unittest.TestCase):
    """The page itself: every control wired to a real call (checked again in a browser by tests/e2e)."""

    @classmethod
    def setUpClass(cls):
        cls.html = PAGE.read_text(encoding="utf-8")

    def test_hand_off_cards_offer_copy_claim_done_and_cant(self):
        for marker in ("data-ho-copy", 'data-ho-act="claim"', 'data-ho-act="done"', 'data-ho-act="cant"',
                       "/api/v1/live/jobs/"):
            self.assertIn(marker, self.html)

    def test_post_status_comes_from_the_publisher(self):
        self.assertIn("r.published === 'posted' ? 'PUBLISHED'", self.html)
        self.assertIn("POST_BY_HAND", self.html)

    def test_approvals_can_ask_for_changes_with_a_note(self):
        self.assertIn('data-apr-act="CHANGES"', self.html)
        self.assertIn("liveDecide(apr.id, 'changes', note)", self.html)

    def test_no_campaign_placeholder_sent_with_new_posts(self):
        self.assertNotIn("campaign: 'Command Center'", self.html)
        self.assertNotIn("<option>YouTube</option>", self.html)


if __name__ == "__main__":
    unittest.main()
