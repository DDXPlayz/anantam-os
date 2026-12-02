"""Team from chat (roles as templates), acting founder for a period, pause and resume."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


def build():
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    return build_org(Settings(), env=env, senders={"telegram": FakeSender()}), env


def say(org, text, chat="100", button=None):
    return org.dispatcher.handle(InboundMessage("telegram", chat, text=text, button_reply=button))


class TestTeam(unittest.TestCase):
    def test_add_remove_and_restart(self):
        org, env = build()
        self.assertIn("Only someone who manages people", say(org, "team add: Kabir | telegram:555 | volunteer", "300"))
        self.assertIn("Roles:", say(org, "team add: Kabir | telegram:555 | wizard"))
        self.assertIn("can't be given from chat", say(org, "team add: Kabir | telegram:555 | founder"))
        self.assertIn("Added kabir as co manager", say(org, "team add: Kabir | telegram:555 | co_manager"))
        self.assertTrue(org.access.can("kabir", "leads.handle"))
        self.assertIn("Nothing waiting", say(org, "jobs", "555"))          # Kabir can talk to the PA now
        self.assertIn("kabir: co_manager", say(org, "team"))
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.assertTrue(org2.access.can("kabir", "leads.handle"))
        self.assertEqual(org2.dispatcher.team.get("telegram:555"), "kabir")
        self.assertIn("Removed kabir", say(org2, "team remove: Kabir"))
        self.assertFalse(org2.access.can("kabir", "leads.handle"))
        self.assertIn("Someone from the team", say(org2, "hello", "555"))
        self.assertIn("can't be removed", say(org2, "team remove: dhruva"))

    def test_acting_founder(self):
        org, _ = build()
        self.assertIn("isn't on the team", say(org, "acting founder: zoya until 31/12"))
        until = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%d/%m")
        r = say(org, f"acting founder: asha until {until}")
        self.assertIn("asha is acting founder", r)
        self.assertTrue(org.access.can("asha", "decisions.founder"))
        later = datetime.now(timezone.utc) + timedelta(days=7)
        self.assertFalse(org.access.can("asha", "decisions.founder", later))


class TestPause(unittest.TestCase):
    def test_pause_keeps_collecting_then_resume_publishes(self):
        org, _ = build()
        self.assertIn("Only someone with the pause switch", say(org, "pause posting", "300"))
        self.assertIn("Paused posting", say(org, "pause posting"))
        say(org, "session done, 18 students")
        say(org, "yes")
        req = org.desk.pending()[0]                                  # the draft still arrives
        self.assertIn("Approved", org.desk.handle_button("asha", f"approve:{req.id}"))
        self.assertEqual(org.publisher.held, [req.id])
        self.assertNotIn(req.id, org.publisher.published)
        self.assertIn("Resumed", say(org, "resume"))
        self.assertEqual(org.publisher.published[req.id], "manual")
        self.assertEqual(org.publisher.held, [])

    def test_pause_outreach_stops_sending(self):
        org, _ = build()
        say(org, "pause outreach")
        from app.gate.outbound import OutboundAction
        d = org.gate.check(OutboundAction("email", "email", recipient="a@b.org", campaign_id="c"))
        self.assertIn("outreach paused", d.reasons[0])
        self.assertIn("pause posting, pause outreach", say(org, "pause the moon"))


if __name__ == "__main__":
    unittest.main()
