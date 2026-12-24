"""Personal reminders the person asks for, and friendly small talk."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.wiring import build_org
from app.wiring_personal import parse_reminder
from tests.test_e2e_loop import ENV, FakeSender

NOW = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)          # Wed 11:30 IST


class TestParse(unittest.TestCase):
    def test_phrases(self):
        cases = {
            "remind me to call Priya tomorrow at 5pm": ("call Priya", datetime(2026, 12, 3, 11, 30)),
            "remind me to send the report at 17:30": ("send the report", datetime(2026, 12, 2, 12, 0)),
            "remind me about the DPS visit on 5/12": ("the DPS visit", datetime(2026, 12, 5, 3, 30)),
            "remind me to stretch at 9am": ("stretch", datetime(2026, 12, 3, 3, 30)),
        }
        for text, (what, when) in cases.items():
            got = parse_reminder(text, NOW)
            self.assertEqual(got, (what, when.replace(tzinfo=timezone.utc)), text)
        self.assertIsNone(parse_reminder("remind me to check inbox", NOW))


class TestFlow(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=env, senders={"telegram": self.tg})
        self.env = env

    def say(self, text="", button=None):
        r = self.org.dispatcher.handle(InboundMessage("telegram", "100", text=text, button_reply=button))
        self.org.deliver()
        return r

    def test_set_fire_snooze_done(self):
        self.assertIn("I'll remind you", self.say("remind me to call Priya tomorrow at 5pm"))
        self.assertIn("call Priya", self.say("reminders"))
        later = datetime.now(timezone.utc) + timedelta(days=2)
        self.assertEqual(self.org.send_personal_reminders(later), 1)
        to, text, buttons = self.tg.sent[-1]
        self.assertEqual(to, "100")
        self.assertTrue(text.startswith("Reminder: call Priya (it was due "))      # two days late, and said so
        self.assertIn("hour", self.say(button=buttons[0]))               # snoozed from now
        now = datetime.now(timezone.utc)
        self.assertEqual(self.org.send_personal_reminders(now + timedelta(minutes=30)), 0)
        self.assertEqual(self.org.send_personal_reminders(now + timedelta(hours=2)), 1)
        self.assertEqual(self.say(button=self.tg.sent[-1][2][1]), "Done. Nice.")

    def test_survives_restart(self):
        self.say("remind me to email Acme on friday")
        self.org.save_state()
        org2 = build_org(Settings(), env=self.env, senders={"telegram": FakeSender()})
        self.assertEqual(len(org2.personal_reminders), 1)

    def test_commitment_with_date_gets_reminder(self):
        self.say("tell Acme we'll send the proposal by friday")
        r = self.say("yes")
        self.assertIn("I'll remind you the day before", r)
        rem = next(iter(self.org.personal_reminders.values()))
        self.assertTrue(rem["what"].startswith("Commitment due"))

    def test_dashboard_phrases(self):
        self.assertIn("dashboard isn't online", self.say("send me the dashboard"))

    def test_small_talk(self):
        self.assertEqual(self.say("thanks!"), "You're welcome!")
        self.assertEqual(self.say("ok"), "Great.")


if __name__ == "__main__":
    unittest.main()
