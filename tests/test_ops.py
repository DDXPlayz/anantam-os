"""Operations notes: real problems reach the founder in plain words, at most once a day per kind."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


class TestOps(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=env, senders={"telegram": self.tg})
        self.now = datetime(2026, 12, 2, 6, tzinfo=timezone.utc)

    def notes(self):
        return [t for to, t, _ in self.tg.sent if t.startswith("System note:") and to == "100"]

    def test_quiet_when_healthy(self):
        self.assertEqual(self.org.ops_check(self.now), [])
        self.assertEqual(self.notes(), [])

    def test_job_failure_reported_once_a_day(self):
        self.org.scheduler.errors.append("reels: RuntimeError: ffmpeg failed")
        self.assertEqual(self.org.ops_check(self.now), ["scheduler"])
        self.assertIn("ffmpeg failed", self.notes()[0])
        self.org.scheduler.errors.append("reels: RuntimeError: again")
        self.assertEqual(self.org.ops_check(self.now + timedelta(hours=1)), [])        # same day: quiet
        self.org.scheduler.errors.append("reels: RuntimeError: next day")
        self.assertEqual(self.org.ops_check(self.now + timedelta(days=1)), ["scheduler"])

    def test_old_errors_not_repeated(self):
        self.org.outreach.errors.append("smtp: SMTPAuthenticationError")
        self.org.ops_check(self.now)
        self.assertEqual(self.org.ops_check(self.now + timedelta(days=2)), [])         # nothing new


if __name__ == "__main__":
    unittest.main()
