"""The Claude lane's pace: a daily cap that starts again at midnight India time and is shared by every Claude call,
the most urgent work first, a few independent jobs at once, old finished jobs dropped, and the founder told when
work only Claude can do has waited a day (with the reason)."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from app.config import Settings
from app.core.facts import Sensitivity
from app.router import claude_lane_sdk as sdk
from app.wiring import build_org
from app.wiring_ops import health_issues
from app.workflows.lane import ClaudeLane, JobStatus, rank
from app.workflows.lane_worker import LaneWorker
from tests.test_e2e_loop import ENV, FakeSender
from tests.test_lane_worker import FakeRouter

IST = timezone(timedelta(hours=5, minutes=30))


def at_ist(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=IST).timestamp()


class DailyCap(unittest.TestCase):
    def test_the_cap_starts_again_at_midnight_india_time(self):
        now = [at_ist(26, 23, 50)]
        b = sdk.Budget(max_calls=2, clock=lambda: now[0])
        b.take()
        b.take()
        with self.assertRaises(sdk.ClaudeLaneLimit) as cm:
            b.take()
        self.assertAlmostEqual(cm.exception.retry_after, 600, delta=1)     # ten minutes to midnight IST
        self.assertIn("today's cap of 2", str(cm.exception))
        self.assertTrue(b.capped)
        now[0] = at_ist(27, 0, 1)
        self.assertFalse(b.capped)
        self.assertEqual(b.left, 2)
        b.take()

    def test_default_and_setting(self):
        self.assertEqual(sdk.max_calls_from({}), sdk.DEFAULT_MAX_CALLS)
        self.assertEqual(sdk.max_calls_from({"CLAUDE_LANE_MAX_CALLS": "40"}), 40)
        self.assertEqual(sdk.max_calls_from({"CLAUDE_LANE_MAX_CALLS": "0"}), 0)       # Claude calls off
        self.assertEqual(sdk.max_calls_from({"CLAUDE_LANE_MAX_CALLS": "lots"}), sdk.DEFAULT_MAX_CALLS)

    def test_queued_jobs_and_direct_calls_share_one_cap(self):
        sdk._SHARED.clear()
        self.addCleanup(sdk._SHARED.clear)
        from app.router.adapters import build_adapters
        adapter = build_adapters(env={"CLAUDE_LANE_DIRECT": "1", "CLAUDE_LANE_MAX_CALLS": "5"})["claude_lane"]
        runner = sdk.lane_runner(sdk.shared_budget({"CLAUDE_LANE_MAX_CALLS": "5"}))
        self.assertIs(adapter.budget, runner.budget)
        self.assertEqual(adapter.budget.max_calls, 5)


class Order(unittest.TestCase):
    def test_what_a_person_asked_for_goes_before_background_research(self):
        lane = ClaudeLane()
        research = lane.submit("social.trends", "x", "y", Sensitivity.INTERNAL)
        routine = lane.submit("strategy.weekly", "x", "y", Sensitivity.INTERNAL)
        asked = lane.submit("social.post", "x", "y", Sensitivity.INTERNAL)
        goal = lane.submit("growth.leads", "x", "y", Sensitivity.INTERNAL, priority=1)
        self.assertEqual([rank(j) for j in (research, routine, asked, goal)], [3, 2, 0, 1])
        self.assertEqual([lane.claim_next().id for _ in range(4)], [asked.id, goal.id, routine.id, research.id])

    def test_priority_survives_a_restart(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        job = org.lane.submit("growth.leads", "x", "y", Sensitivity.INTERNAL, priority=1)
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.assertEqual(org2.lane.jobs[job.id].priority, 1)


class Concurrency(unittest.TestCase):
    def test_a_few_independent_jobs_at_once_never_two_of_a_kind(self):
        lane = ClaudeLane()
        for kind in ("critic.review", "critic.review", "strategy.weekly", "growth.review"):
            lane.submit(kind, "x", "y", Sensitivity.INTERNAL)
        w = LaneWorker(lane, FakeRouter(), lambda job: "ok", mode="auto", concurrency=2)
        a, b = w.claim(), w.claim()
        self.assertNotEqual(a.kind, b.kind)
        self.assertIsNone(w.claim())                                  # two at once is the limit
        w.finish(a, "done", "claude")
        c = w.claim()
        self.assertIsNotNone(c)
        self.assertNotIn(c.kind, {b.kind})
        self.assertEqual(LaneWorker(lane, concurrency=99).concurrency, 4)


class Pruning(unittest.TestCase):
    def test_finished_jobs_go_after_thirty_days_and_saving_skips_finished_ones(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        old, recent, followed = (org.lane.submit("critic.review", "x", "y", Sensitivity.INTERNAL) for _ in range(3))
        for j in (old, recent, followed):
            org.lane.complete(j.id, "result")
        long_ago = datetime.now(timezone.utc) - timedelta(days=31)
        old.finished_at = followed.finished_at = long_ago
        queued = org.lane.submit("social.trends", "x", "y", Sensitivity.INTERNAL)
        org.save_state()
        with mock.patch.object(org.journal, "put_record", wraps=org.journal.put_record) as put:
            org.save_state()
        self.assertFalse([c for c in put.call_args_list if c.args[0] == "lane" and c.args[1] == old.id])
        self.assertTrue([c for c in put.call_args_list if c.args[0] == "lane" and c.args[1] == queued.id])
        self.assertEqual(org.lane_worker.prune({followed.id}), [old.id])
        org.lane.jobs[old.id] = old                                   # put back to test the wired-in prune
        org.lane_worker.prune_saved()
        self.assertNotIn(old.id, org.lane.jobs)
        org2 = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.assertNotIn(old.id, org2.lane.jobs)
        self.assertIn(recent.id, org2.lane.jobs)
        self.assertEqual(org2.lane.jobs[queued.id].status, JobStatus.QUEUED)


class WaitingTooLong(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   CLAUDE_LANE_WORKER="claude")
        self.org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.now = datetime.now(timezone.utc)
        self.job = self.org.lane.submit("growth.leads", "x", "y", Sensitivity.INTERNAL)

    def test_told_after_a_day_with_the_reason(self):
        self.org.lane_worker.runner = None
        self.assertNotIn("lane_waiting", health_issues(self.org, self.now))
        self.job.created_at = self.now - timedelta(hours=25)
        note = health_issues(self.org, self.now)["lane_waiting"]
        self.assertIn("growth.leads", note)
        self.assertIn("isn't signed in", note)

    def test_the_reason_names_the_daily_cap(self):
        budget = sdk.Budget(max_calls=1)
        budget.take()

        def runner(job):
            return "x"
        runner.budget = budget
        self.org.lane_worker.runner = runner
        self.job.created_at = self.now - timedelta(hours=25)
        self.assertIn("today's cap of 1", health_issues(self.org, self.now)["lane_waiting"])


if __name__ == "__main__":
    unittest.main()
