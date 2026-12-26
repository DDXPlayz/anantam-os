"""Claude lane, strategist, and the MCP connector, end to end through the real server endpoints."""
import io
import os
import unittest
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.core.facts import Sensitivity
from app.departments.strategist import parse_proposals
from app.wiring import build_org
from app.workflows.lane import ClaudeLane, JobStatus, LaneError
from tests.test_e2e_loop import ENV, FakeSender
from tools import claude_lane_mcp as mcp

GOOD = """CAMPAIGN: CSR spotlight series
GOAL: 5 replies from CSR heads in Delhi NCR
CHANNELS: LinkedIn, email
WHY NOW: 28 students completed the balsa car build last week.
FIRST STEP: Draft a LinkedIn post and a 3-line email template.
---
CAMPAIGN: Run more workshops in December
GOAL: schedule more sessions in two schools
CHANNELS: none
WHY NOW: demand
FIRST STEP: schedule more sessions with the schools
---
CAMPAIGN: Parents' showcase reel
GOAL: 2,000 views on Instagram
CHANNELS: Instagram
WHY NOW: Photos from consented students are available.
FIRST STEP: Draft a 30-second reel script."""


class TestLaneCore(unittest.TestCase):
    def test_refuses_confidential_and_children(self):
        lane = ClaudeLane()
        for s in (Sensitivity.CONFIDENTIAL, Sensitivity.PARTICIPANT):
            with self.assertRaises(LaneError):
                lane.submit("x", "do", "ctx", s)

    def test_claim_and_timeout(self):
        now = [datetime(2026, 12, 2, tzinfo=timezone.utc)]
        lane = ClaudeLane(clock=lambda: now[0])
        j = lane.submit("x", "do", "ctx", Sensitivity.INTERNAL)
        self.assertEqual(lane.claim_next().id, j.id)
        self.assertIsNone(lane.claim_next())
        now[0] += timedelta(hours=3)
        self.assertEqual(lane.claim_next().id, j.id)          # stale claim released

    def test_paused(self):
        lane = ClaudeLane()
        lane.submit("x", "do", "ctx", Sensitivity.PUBLIC)
        lane.paused = True
        self.assertIsNone(lane.claim_next())

    def test_parse_drops_programme_planning(self):
        ps = parse_proposals(GOOD)
        self.assertEqual([p.title for p in ps], ["CSR spotlight series", "Parents' showcase reel"])


class TestLaneEndToEnd(unittest.TestCase):
    def setUp(self):
        os.environ["LANE_TOKEN"] = "lane-test-token"
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1"), senders={"telegram": self.tg})
        state = AppState(Secrets("tg", None, None), self.org.dispatcher, outbox=self.org.outbox, org=self.org)
        self.client = TestClient(create_app(state), base_url="https://testserver")

    def tearDown(self):
        os.environ.pop("LANE_TOKEN", None)

    def opener(self):
        """Routes the connector's HTTP calls into the test server."""
        client = self.client

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def open_(req, timeout=30):
            path = req.full_url.split("testserver", 1)[1]
            r = client.post(path, content=req.data, headers=dict(req.header_items()))
            if r.status_code >= 400:
                import urllib.error
                raise urllib.error.URLError(f"HTTP {r.status_code}")
            return Resp(r.content)
        return open_

    def mcp_call(self, name, args=None, token="lane-test-token"):
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}}
        out = mcp.handle(msg, base="https://testserver", token=token, opener=self.opener())
        return out["result"]["content"][0]["text"]

    def test_weekly_strategy_through_connector(self):
        self.org.strategist.weekly(datetime.now(timezone.utc))
        text = self.mcp_call("anantam_next_job")
        self.assertIn("growth strategist", text)
        job_id = text.split()[1]
        self.assertEqual(self.mcp_call("anantam_submit_result", {"job_id": job_id, "result": GOOD}), "submitted")
        cards = [(to, t, b) for to, t, b in self.tg.sent if b]
        self.assertEqual(len(cards), 2)                       # programme-planning proposal dropped
        self.assertTrue(all(to == "100" for to, _, _ in cards))   # founder only (Tier 3)
        approve = [b for b in cards[0][2] if b.startswith("approve:")][0]
        self.assertIn("Approved", self.org.desk.handle_button("dhruva", approve))
        strategy = [f for f in self.org.facts.all() if f.kind == "strategy" and self.org.facts.is_current(f.id)]
        self.assertEqual(len(strategy), 1)
        plan = self.mcp_call("anantam_next_job")               # the approved campaign starts: its plan comes first
        self.assertIn("(strategy.plan)", plan)
        self.assertEqual([g.source for g in self.org.work.goals.values()], [f"approval:{approve.split(':')[1]}"])
        for free in ("critic.review", "opportunity.research"):  # feedback and grants need no plan (ADR-0025)
            self.assertIn(f"({free})", self.mcp_call("anantam_next_job"))
        self.assertEqual(self.mcp_call("anantam_next_job"), "no jobs")         # everything else waits for it

    def test_wrong_token_refused(self):
        self.org.strategist.weekly(datetime.now(timezone.utc))
        self.assertTrue(self.mcp_call("anantam_next_job", token="nope").startswith("error"))
        self.assertEqual(self.org.lane.queued()[0].status, JobStatus.QUEUED)

    def test_lane_closed_without_token_configured(self):
        os.environ.pop("LANE_TOKEN")
        r = self.client.post("/lane/next", headers={"Authorization": "Bearer "})
        self.assertEqual(r.status_code, 403)

    def test_protocol_basics(self):
        init = mcp.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "x"}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "anantam-lane")
        tools = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, {"anantam_next_job", "anantam_submit_result"})
        self.assertIsNone(mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_connector_refuses_plain_http(self):
        with self.assertRaises(RuntimeError):
            mcp.call_server("/lane/next", base="http://example.com", token="x")

    def test_lane_jobs_survive_restart(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "a.db")
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=path)
        o1 = build_org(Settings(), env=env, senders={})
        o1.strategist.weekly(datetime.now(timezone.utc))
        o1.save_state()
        o2 = build_org(Settings(), env=env, senders={})
        self.assertEqual(len(o2.lane.queued()), 1)
        self.assertEqual(o2.lane.queued()[0].kind, "strategy.weekly")


if __name__ == "__main__":
    unittest.main()
