"""Scheduled jobs: morning brief, reminders, upcoming sessions, once-per-day guarantees."""
import os
import tempfile
import unittest
from datetime import datetime, time, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.pa.reminders import ActivityStatus
from app.wiring import build_org
from app.workflows.scheduler import Job, Scheduler
from tests.test_e2e_loop import ENV, FakeSender


def utc(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


def at_ist(day, hh, mm):
    return datetime(2026, 12, day, hh, mm, tzinfo=timezone(timedelta(hours=5, minutes=30))).astimezone(timezone.utc)


class TestSchedulerCore(unittest.TestCase):
    def test_runs_once_per_day_after_time(self):
        runs = []
        s = Scheduler()
        s.add(Job("brief", time(8, 17), lambda now: runs.append(now)))
        self.assertEqual(s.tick(at_ist(2, 8, 0)), [])
        self.assertEqual(s.tick(at_ist(2, 8, 20)), ["brief"])
        self.assertEqual(s.tick(at_ist(2, 9, 0)), [])
        self.assertEqual(s.tick(at_ist(3, 8, 18)), ["brief"])

    def test_weekly(self):
        s = Scheduler()
        s.add(Job("weekly", time(19, 7), lambda now: None, weekday=6))
        self.assertEqual(s.tick(at_ist(5, 20, 0)), [])          # Saturday
        self.assertEqual(s.tick(at_ist(6, 20, 0)), ["weekly"])  # Sunday

    def test_failing_job_does_not_stop_others(self):
        s = Scheduler()
        s.add(Job("bad", time(1, 0), lambda now: 1 / 0))
        s.add(Job("good", time(1, 0), lambda now: None))
        self.assertEqual(s.tick(at_ist(2, 2, 0)), ["good"])
        self.assertIn("ZeroDivisionError", s.errors[0])


class TestJobs(unittest.TestCase):
    def setUp(self):
        self.tg = FakeSender()
        self.path = os.path.join(tempfile.mkdtemp(), "aos.db")
        self.org = build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=self.path),
                             senders={"telegram": self.tg})
        self.d = self.org.dispatcher

    def say(self, text, when):
        r = self.d.handle(InboundMessage("telegram", "100", text=text, received_at=when))
        self.org.deliver()
        return r

    def test_upcoming_then_reminder_then_report(self):
        r = self.say("We have a workshop at the Sector 15 school on 5/12", at_ist(2, 10, 0))
        self.assertIn("upcoming session on Sat 05 Dec", r)
        self.assertIn("Noted for Sat 05 Dec", self.say("yes", at_ist(2, 10, 1)))
        act = self.d.activities[0]
        self.assertEqual(act.status, ActivityStatus.EXPECTED)

        self.org.scheduler.tick(at_ist(5, 19, 0))                     # same day: not yet due
        self.assertFalse(any("Did" in t for _, t, _ in self.tg.sent))
        self.org.scheduler.tick(at_ist(6, 19, 0))                     # next evening: reminder
        self.assertTrue(any(t.startswith("Did \"We have a workshop") for _, t, _ in self.tg.sent))

        r = self.say("done, 31 students came", at_ist(6, 20, 0))
        self.assertIn("Confirm 31 students", r)
        self.assertEqual(self.d.pending_intake["telegram:100"].activity.id, act.id)   # linked to the plan
        self.assertEqual(act.status, ActivityStatus.HELD)

    def test_postponed_via_reminder(self):
        self.say("workshop on 5/12 at the community centre", at_ist(2, 10, 0))
        self.say("haan", at_ist(2, 10, 1))
        self.org.scheduler.tick(at_ist(6, 19, 0))
        r = self.say("postponed", at_ist(6, 19, 5))
        self.assertIn("Which day", r)
        r = self.say("12/12", at_ist(6, 19, 6))
        self.assertIn("Sat 12 Dec", r)
        self.assertEqual(self.d.activities[0].status, ActivityStatus.POSTPONED)

    def test_cancelled_via_reminder(self):
        self.say("session on 5/12 at the NGO", at_ist(2, 10, 0))
        self.say("yes", at_ist(2, 10, 1))
        self.org.scheduler.tick(at_ist(6, 19, 0))
        self.assertIn("cancelled", self.say("cancel ho gaya", at_ist(6, 19, 5)))
        self.org.scheduler.tick(at_ist(7, 19, 0))
        self.assertEqual(sum("Did" in t or "nudge" in t for _, t, _ in self.tg.sent), 1)

    def test_at_most_two_reminders(self):
        self.say("demo on 5/12 at the library", at_ist(2, 10, 0))
        self.say("yes", at_ist(2, 10, 1))
        for day in (6, 7, 8, 9):
            self.org.scheduler.tick(at_ist(day, 19, 0))
        self.assertEqual(sum("Did" in t or "nudge" in t for _, t, _ in self.tg.sent), 2)

    def test_past_date_is_not_an_upcoming_session(self):
        r = self.say("the workshop on 1/12 was great", at_ist(2, 10, 0))
        self.assertNotIn("upcoming", r)

    def test_morning_brief_lists_waiting_approvals(self):
        now = datetime.now(timezone.utc)
        self.say("session done, 20 students", now)
        self.say("yes", now)
        self.org.morning_brief(now + timedelta(hours=1))
        brief = [t for to, t, _ in self.tg.sent if t.startswith("Brief for")]
        self.assertEqual(len(brief), 1)
        self.assertIn("post for instagram", brief[0])
        self.assertIn("confirmed participant count: 20", brief[0])
        self.assertIn("Basic (no AI keys yet)", brief[0])

    def test_brief_not_repeated_after_restart(self):
        self.org.scheduler.tick(at_ist(3, 8, 30))
        n = len(self.tg.sent)
        org2 = build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=self.path),
                         senders={"telegram": self.tg})
        org2.scheduler.tick(at_ist(3, 9, 0))
        self.assertEqual(len(self.tg.sent), n)

    def test_no_programme_planning(self):
        r = self.say("schedule my sessions for next week", at_ist(2, 10, 0))
        self.assertIn("Programme design and scheduling are yours", r)
        self.assertEqual(self.d.activities, [])

    def test_postpone_and_cancel_without_reminder(self):
        self.say("workshop at Sector 21 school on 11/12", at_ist(2, 10, 0))
        self.say("yes", at_ist(2, 10, 1))
        self.say("demo at Rohini library on 12/12", at_ist(2, 10, 2))
        self.say("yes", at_ist(2, 10, 3))
        self.assertIn("Which session", self.say("workshop postponed to 14/12", at_ist(2, 11, 0)))
        self.assertIn("Mon 14 Dec", self.say("Sector 21 workshop postponed to 14/12", at_ist(2, 11, 1)))
        self.assertIn("cancelled", self.say("Rohini demo cancelled", at_ist(2, 11, 2)))
        self.assertIn("nothing to change", self.say("aaj ka session cancel ho gaya", at_ist(2, 11, 3)))
        statuses = sorted(a.status.value for a in self.d.activities)
        self.assertEqual(statuses, ["cancelled", "postponed"])            # no bogus report sessions


if __name__ == "__main__":
    unittest.main()
