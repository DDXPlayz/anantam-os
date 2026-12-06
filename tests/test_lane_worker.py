"""The lane worker does Claude lane jobs inside the server: Claude first, free models only where that's safe."""
import os
import tempfile
import unittest

from app.config import Settings
from app.core.facts import Sensitivity
from app.router.claude_lane_sdk import ClaudeLaneLimit
from app.router.policy import CallResult, QueueTicket
from app.wiring import build_org
from app.workflows.lane import ClaudeLane, JobStatus, credit
from app.workflows.lane_worker import LaneWorker, build_worker
from tests.test_e2e_loop import ENV, FakeSender


class FakeRouter:
    def __init__(self, answer="FREE ANSWER", route="groq-large"):
        self.answer, self.route, self.calls = answer, route, []

    def call(self, capability, sensitivity, payload, **kw):
        self.calls.append((capability, sensitivity, payload))
        if self.answer is None:
            return QueueTicket(capability, sensitivity, kw.get("priority"), "no permitted route available", at=None)
        return CallResult(self.route, "gpt-oss-120b", self.answer)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def lane_with(*kinds):
    lane, done = ClaudeLane(), []
    for k in set(kinds):
        lane.on_result(k, done.append)
    for k in kinds:
        lane.submit(k, f"do {k}", "ctx", Sensitivity.INTERNAL)
    return lane, done


class TestLaneWorker(unittest.TestCase):
    def test_claude_does_the_job_when_available(self):
        lane, done = lane_with("critic.review")
        router = FakeRouter()
        w = LaneWorker(lane, router, lambda job: "CLAUDE ANSWER", mode="auto")
        self.assertTrue(w.step())
        self.assertEqual((done[0].result, done[0].done_by), ("CLAUDE ANSWER", "claude"))
        self.assertEqual(router.calls, [])
        self.assertEqual(credit(done[0]), "")

    def test_free_model_takes_over_at_the_plan_limit_and_says_so(self):
        lane, done = lane_with("strategy.weekly", "critic.review")
        clock = Clock()

        def limited(job):
            raise ClaudeLaneLimit("limit", retry_after=3600)
        w = LaneWorker(lane, FakeRouter(), limited, mode="auto", clock=clock)
        self.assertTrue(w.step())
        self.assertEqual(done[0].done_by, "free:groq-large (gpt-oss-120b)")
        self.assertIn("free model", credit(done[0]))
        self.assertFalse(w.claude_ready())                     # resting until the plan resets
        self.assertTrue(w.step())
        clock.t += 3601
        self.assertTrue(w.claude_ready())

    def test_web_research_jobs_never_go_to_a_free_model(self):
        lane, done = lane_with("growth.leads", "social.trends", "opportunity.research", "outreach.campaign")
        router = FakeRouter()
        w = LaneWorker(lane, router, None, mode="auto")
        self.assertFalse(w.step())
        self.assertEqual((done, router.calls), ([], []))
        self.assertEqual(len(lane.queued()), 4)
        self.assertIn("growth.leads", w.status()["waiting_for_claude"])

    def test_code_building_never_runs_in_the_server(self):
        lane, done = lane_with("developer.build")
        w = LaneWorker(lane, FakeRouter(), lambda job: "built", mode="claude")
        self.assertFalse(w.step())
        self.assertEqual(lane.queued()[0].kind, "developer.build")

    def test_claude_mode_never_uses_free_models(self):
        lane, done = lane_with("critic.review")
        router = FakeRouter()
        w = LaneWorker(lane, router, None, mode="claude")
        self.assertFalse(w.step())
        self.assertEqual(router.calls, [])

    def test_no_route_puts_the_job_back_and_waits(self):
        lane, done = lane_with("critic.review")
        clock = Clock()
        w = LaneWorker(lane, FakeRouter(answer=None), None, mode="free", clock=clock)
        self.assertFalse(w.step())
        job = next(iter(lane.jobs.values()))
        self.assertEqual(job.status, JobStatus.QUEUED)
        self.assertIsNone(w.claim())                           # backs off instead of hammering
        clock.t += 31 * 60
        self.assertIsNotNone(w.claim())

    def test_off_does_nothing(self):
        lane, done = lane_with("critic.review")
        w = LaneWorker(lane, FakeRouter(), lambda j: "x", mode="off")
        self.assertFalse(w.step())

    def test_a_failing_handler_does_not_stop_the_worker(self):
        lane = ClaudeLane()

        def boom(job):
            raise ValueError("bad")
        lane.on_result("critic.review", boom)
        lane.submit("critic.review", "x", "y", Sensitivity.INTERNAL)
        w = LaneWorker(lane, FakeRouter(), lambda j: "ok", mode="auto")
        self.assertTrue(w.step())
        self.assertIn("handler", w.errors[-1])

    def test_build_worker_from_env_and_chat_status(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   CLAUDE_LANE_WORKER="free")
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.assertEqual(org.lane_worker.mode, "free")
        self.assertIsNone(org.lane_worker.runner)
        w = build_worker(org, dict(env, CLAUDE_LANE_WORKER="nonsense"))
        self.assertEqual(w.mode, "off")
        self.assertIn("Lane worker: free", org.lane_worker.summary())

    def test_paid_credentials_mean_no_claude(self):
        from app.workflows.lane_worker import claude_runner_from_env
        self.assertIsNone(claude_runner_from_env({"ANTHROPIC_API_KEY": "x"}))


if __name__ == "__main__":
    unittest.main()


class TestLaneWorkerInServer(unittest.TestCase):
    def test_server_does_queued_lane_jobs_by_itself(self):
        import time

        from fastapi.testclient import TestClient

        from app.api.main import AppState, Secrets, create_app
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   CLAUDE_LANE_WORKER="free")
        tg = FakeSender()
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        org.lane_worker.router = FakeRouter("VERDICT: Clear mission.")
        org.critic.request()
        state = AppState(Secrets(), org.dispatcher, outbox=org.outbox, org=org)
        old = os.environ.get("AOS_SCHEDULER")
        os.environ["AOS_SCHEDULER"] = "0"
        try:
            with TestClient(create_app(state)):
                for _ in range(100):
                    if not org.lane.queued() and org.facts.current("org:anantam", "critique") is not None:
                        break
                    time.sleep(0.05)
        finally:
            os.environ.pop("AOS_SCHEDULER") if old is None else os.environ.__setitem__("AOS_SCHEDULER", old)
        critique = org.facts.current("org:anantam", "critique")
        self.assertIsNotNone(critique)
        self.assertEqual(critique.writer, "ai:critic (free:groq-large)")
        self.assertTrue(any("Clear mission" in t and "free model" in t for _, t, _ in tg.sent))
