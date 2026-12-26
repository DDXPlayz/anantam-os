"""Self-check: problems are told once with a fix, resolved ones are announced, bounces pause outreach."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.facts import Sensitivity
from app.departments.outreach import Stage
from app.wiring import build_org
from app.workflows.watchdog import Issue, Watchdog
from tests.test_e2e_loop import ENV, FakeSender

NOON = datetime(2026, 12, 3, 6, 30, tzinfo=timezone.utc)        # 12:00 IST


def build(**extra):
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), **extra)
    tg = FakeSender()
    return build_org(Settings(), env=env, senders={"telegram": tg}), tg


class Core(unittest.TestCase):
    def test_told_once_reminded_daily_and_resolved(self):
        state = {"on": True}
        dog = Watchdog(checks=[lambda now: [Issue("x", "broken", "fix it")] if state["on"] else []])
        self.assertEqual(len(dog.run(NOON)[0]), 1)
        self.assertEqual(dog.run(NOON + timedelta(hours=2))[0], [])
        self.assertEqual(len(dog.run(NOON + timedelta(hours=25))[0]), 1)
        state["on"] = False
        self.assertEqual(dog.run(NOON + timedelta(hours=27)), ([], ["broken"]))


class Wired(unittest.TestCase):
    def texts(self, tg):
        return [t for _, t, _ in tg.sent]

    def test_stale_lane(self):
        org, tg = build(LANE_TOKEN="t")
        job = org.lane.submit("strategy.weekly", "x", "y", Sensitivity.INTERNAL)
        job.created_at = NOON - timedelta(hours=40)
        self.assertEqual(org.run_watchdog(NOON), 1)
        msg = [t for t in self.texts(tg) if "Claude hasn't picked up work" in t]
        self.assertEqual(len(msg), 1)
        self.assertIn("run_lane.ps1", msg[0])
        org.lane.claim_next()
        org.run_watchdog(NOON + timedelta(hours=2))
        self.assertTrue(any(t.startswith("Sorted:") for t in self.texts(tg)))

    def test_no_lane_no_nagging(self):
        org, tg = build()
        org.lane.submit("strategy.weekly", "x", "y", Sensitivity.INTERNAL).created_at = NOON - timedelta(days=5)
        self.assertEqual(org.run_watchdog(NOON), 0)

    def test_quiet_at_night_unless_serious(self):
        org, tg = build(LANE_TOKEN="t")
        org.lane.submit("strategy.weekly", "x", "y", Sensitivity.INTERNAL).created_at = NOON - timedelta(days=2)
        night = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)                 # 01:30 IST
        self.assertEqual(org.run_watchdog(night), 0)
        self.assertEqual(org.run_watchdog(night + timedelta(hours=8)), 1)     # 09:30 IST

    def test_bounces_pause_outreach(self):
        org, tg = build()
        today = NOON.date().isoformat()
        for i in range(50):
            lead, _ = org.outreach.add_lead(f"Org {i}", f"a{i}@org{i}.example", "csr", "funds school STEM labs",
                                            source="https://org.example/csr")
            lead.touches.append({"on": today, "kind": "email", "note": "hi", "message_id": f"m{i}"})
            lead.stage = Stage.BAD_EMAIL if i < 6 else Stage.CONTACTED
        org.run_watchdog(NOON)
        self.assertIn("outreach", org.gate.kill_switches)
        self.assertTrue(any("paused outreach" in t for t in self.texts(tg)))

    def test_health_command(self):
        org, _ = build()
        reply = org.dispatcher.handle(InboundMessage("telegram", "100", text="health"))
        self.assertIn("Nothing is broken", reply)
        self.assertIn("No email account is connected", reply)          # never "all good" while emails can't leave


if __name__ == "__main__":
    unittest.main()
