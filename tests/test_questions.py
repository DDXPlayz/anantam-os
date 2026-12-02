"""A yes/no or follow-up answers only the most recent question; stale questions never steal a reply."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.facts import Status
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


class TestLatestQuestion(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})

    def say(self, text, chat="100", button=None):
        r = self.org.dispatcher.handle(InboundMessage("telegram", chat, text=text, button_reply=button))
        self.org.deliver()
        return r

    def test_stale_consent_question_does_not_steal_intake_yes(self):
        self.say("session done, 20 students")
        self.say("yes")
        self.say("consent: last session | social")              # asked, never answered
        self.say("session done, 25 students")                    # a newer question
        self.assertIn("Confirmed with 25 students", self.say("yes"))
        consent = [f for f in self.org.facts.all() if f.kind == "consent"]
        self.assertEqual(consent, [])                            # the old consent question got nothing

    def test_stale_change_tap_does_not_hijack_next_message(self):
        self.say("session done, 20 students")
        self.say("yes")
        req = self.org.desk.pending()[0]
        self.assertIn("What should change", self.say("", button=f"changes:{req.id}"))
        self.org.dispatcher.last_question["dhruva"] = ("change_note", datetime.now(timezone.utc)
                                                       - timedelta(hours=13))
        self.assertNotIn("new draft", self.say("how many students so far?"))
        self.assertEqual(req.status.value, "pending")

    def test_change_note_right_after_tap_still_works(self):
        self.say("session done, 20 students")
        self.say("yes")
        req = self.org.desk.pending()[0]
        self.say("", button=f"changes:{req.id}")
        self.assertIn("new draft", self.say("use the Hindi caption"))

    def test_programme_yes_only_right_after_its_question(self):
        self.say("programme: a six-week Arduino racing challenge for grades 6 to 10")
        self.say("decided: we will post daily")                  # newer question: a decision read-back
        self.assertIn("Recorded as a decision", self.say("yes"))
        prog = self.org.facts.current("org:anantam", "programme")
        self.assertIsNone(prog)

    def test_late_number_still_confirms_report(self):
        self.say("session done, about 30 kids")
        self.say("how many sessions have we done?")              # a question in between asks nothing back
        self.assertIn("Confirmed with 28 students", self.say("28"))
        f = self.org.facts.current(f"activity:{self.org.dispatcher.activities[0].id}", "participant_count")
        self.assertEqual((f.value, f.status), (28, Status.VERIFIED))


if __name__ == "__main__":
    unittest.main()
