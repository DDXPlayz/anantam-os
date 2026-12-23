"""Talking on the dashboard: sender comes from the session, CSRF and rate limits hold, and the voice review
only acts on whole commands about the item it just read."""
import os
import re
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from app.dashboard.talk import TEXT_PER_MINUTE, Talk
from app.demo import ai_keys, build_demo
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalStatus
from tests.test_dashboard import make


class TalkBase(unittest.TestCase):
    def setUp(self):
        app, self.state, self.org = build_demo()
        self.c = TestClient(app)
        self.c.get("/demo/dashboard", follow_redirects=False)
        page = self.c.get("/dashboard").text
        self.csrf = re.search(r'data-csrf="([0-9a-f]+)"', page).group(1)

    def say(self, text="", **body):
        r = self.c.post("/dashboard/talk", json={"text": text, **body}, headers={"X-CSRF": self.csrf})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def pending(self):
        return sorted(self.org.desk.pending(), key=lambda r: r.created_at)


class TestTalk(TalkBase):
    def test_needs_session_and_csrf(self):
        self.assertEqual(self.c.post("/dashboard/talk", json={"text": "hi"}).status_code, 403)
        bad = self.c.post("/dashboard/talk", json={"text": "hi"}, headers={"X-CSRF": "nope"})
        self.assertEqual(bad.status_code, 403)
        self.c.cookies.clear()
        gone = self.c.post("/dashboard/talk", json={"text": "hi"}, headers={"X-CSRF": self.csrf})
        self.assertEqual(gone.status_code, 401)

    def test_sender_is_the_session_not_the_page(self):
        j = self.say("decided: we meet on Fridays", sender="stranger", person="someone")
        self.assertIn("decision", j["messages"][0])
        self.assertIn("Recorded", self.say("yes")["messages"][0])

    def test_good_morning_gives_the_brief_and_leaves_no_chat_copy(self):
        before = len(self.org.outbox.messages)
        j = self.say("Arthur, good morning")
        self.assertGreaterEqual(len(j["messages"]), 2)
        self.assertEqual(len(self.org.outbox.messages), before)

    def test_review_approve_rework_skip(self):
        first = self.pending()
        self.assertGreaterEqual(len(first), 2)
        j = self.say("Arthur, what's my review?")
        self.assertTrue(j["review"])
        self.assertTrue(j["panel"]["items"][0]["current"])
        self.say("approved")
        self.assertIsNot(first[0].status, ApprovalStatus.PENDING)
        self.assertIs(first[1].status, ApprovalStatus.PENDING)
        self.say("get this reworked: make it shorter")
        self.assertIs(first[1].status, ApprovalStatus.CHANGES)
        self.assertEqual(first[1].note, "make it shorter")

    def test_a_word_inside_a_sentence_never_approves(self):
        item = self.pending()[0]
        self.say("what's my review")
        for text in ("not approved", "has this been approved?", "approved by whom", "don't approve it"):
            self.say(text)
            self.assertIs(item.status, ApprovalStatus.PENDING, text)

    def test_yes_after_the_brief_starts_the_review(self):
        # The page opens with the brief, which ends "Shall I bring all 3 up?". "yes" must not be a shrug.
        j = self.say("yes")
        self.assertTrue(j["review"])
        self.assertIn("waiting", j["messages"][0])
        self.assertIn("Approved, rework, or skip?", j["messages"][-1])

    def test_bring_them_up_after_the_brief_starts_the_review(self):
        self.assertTrue(self.say("bring them up")["review"])
        self.say("stop")
        self.assertTrue(self.say("show me")["review"])

    def test_yes_still_answers_another_question_first(self):
        self.say("decided: we meet on Fridays")
        j = self.say("yes")
        self.assertFalse(j["review"])
        self.assertIn("Recorded", j["messages"][0])

    def test_yes_with_nothing_waiting_does_not_open_a_review(self):
        for r in self.pending():
            self.org.desk.approve(r.id, "founder")
        self.assertFalse(self.say("yes")["review"])

    def test_approved_outside_a_review_approves_nothing(self):
        waiting = len(self.pending())
        self.say("approved")
        self.assertEqual(len(self.pending()), waiting)

    def test_rework_then_note_and_cancel(self):
        item = self.pending()[0]
        self.say("review")
        self.assertIn("What should change", self.say("rework")["messages"][0])
        self.say("cancel")
        self.assertIs(item.status, ApprovalStatus.PENDING)
        self.say("review")
        self.say("rework")
        self.say("mention the wind tunnel")
        self.assertEqual(item.note, "mention the wind tunnel")

    def test_skip_keeps_it_waiting(self):
        item = self.pending()[0]
        self.say("review")
        self.say("skip")
        self.assertIs(item.status, ApprovalStatus.PENDING)

    def test_leads_question_opens_the_pipeline_panel(self):
        self.assertEqual(self.say("how many leads on sponsorship?")["panel"]["title"], "Pipeline")

    def test_rate_limit(self):
        for _ in range(TEXT_PER_MINUTE):
            self.say("thanks")
        r = self.c.post("/dashboard/talk", json={"text": "thanks"}, headers={"X-CSRF": self.csrf})
        self.assertEqual(r.status_code, 429)

    def test_recording_without_ai_says_so(self):
        r = self.c.post("/dashboard/talk/voice", content=b"abc", headers={"X-CSRF": self.csrf})
        self.assertEqual(r.status_code, 503)


class TestDemoAi(unittest.TestCase):
    def test_only_ai_settings_leave_the_secret_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".env")
            with open(path, "w", encoding="utf-8") as f:
                f.write("GROQ_API_KEY=a\nTELEGRAM_BOT_TOKEN=b\nOUTREACH_APP_PASSWORD=c\nGEMINI_API_KEY=\n")
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(ai_keys(path), {"GROQ_API_KEY": "a"})


class TestBigApprovals(TalkBase):
    def review_to(self, kind):
        self.say("review")
        for _ in range(10):
            item = self.org.desk.requests[next(iter(self.reviews().values())).current]
            if item.action.kind == kind:
                return item
            self.say("skip")
        self.fail(f"no {kind} in the review")

    def reviews(self):
        return self.talk.reviews

    def setUp(self):
        patcher = mock.patch("app.api.main.Talk", side_effect=self.make_talk)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def make_talk(self):
        self.talk = Talk()
        return self.talk

    def test_a_mandate_needs_confirm(self):
        item = self.review_to("mandate")
        self.assertTrue(self.say("approved")["confirm"])
        self.assertIs(item.status, ApprovalStatus.PENDING)
        self.say("what a day")                                          # anything else drops the read-back
        self.say("confirm")
        self.assertIs(item.status, ApprovalStatus.PENDING)
        self.say("approved")
        self.say("confirm")
        self.assertIs(item.status, ApprovalStatus.APPROVED)

    def test_an_email_batch_is_never_approved_by_voice(self):
        res = self.org.desk.submit(OutboundAction("email_batch", "email", tier=2), "Email batch: 3 emails",
                                   "ai:outreach")
        item = self.review_to("email_batch")
        self.assertEqual(item.id, res.request.id)
        self.say("approved")
        self.say("confirm")
        self.assertIs(item.status, ApprovalStatus.PENDING)


class TestTalkPermissions(unittest.TestCase):
    def test_someone_without_permission_is_offered_nothing_to_approve(self):
        state, c, _ = make()
        c.cookies.set("aos_session", state.auth.make_session("vol"))
        csrf = re.search(r'data-csrf="([0-9a-f]+)"', c.get("/dashboard").text).group(1)
        r = c.post("/dashboard/talk", json={"text": "review"}, headers={"X-CSRF": csrf})
        self.assertEqual(r.json()["messages"], ["Nothing else is waiting."])


if __name__ == "__main__":
    unittest.main()
