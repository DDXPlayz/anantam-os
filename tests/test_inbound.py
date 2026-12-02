"""Inbound inquiries become warm leads with a drafted reply; the brief warns when the Claude lane is stuck."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import httpx

from app.config import Settings
from app.core.facts import Sensitivity
from app.departments.outreach import Stage
from app.pa.brief import compose
from app.router.adapters import build_router
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender
from tests.test_growth import FakeIMAP, FakeSMTP, mail


def ai(request):
    body = json.loads(request.content)
    system, user = body["messages"][0]["content"], body["messages"][1]["content"]
    if "Reply with one word: inquiry" in system:
        out = "inquiry" if "workshop" in user.lower() else "newsletter"
    elif "Draft a short, warm reply" in system:
        out = "Hi Sunita, thank you for reaching out! [Add dates you could talk]. Team Anantam"
    else:
        out = "ok"
    return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})


class TestInbound(unittest.TestCase):
    def setUp(self):
        FakeSMTP.sent, FakeIMAP.inbox = [], []
        env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), OUTREACH_EMAIL="o@anantam.example",
                   OUTREACH_APP_PASSWORD="app-pass")
        router = build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(ai)),
                              claude_lane_active=False)
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=env, router=router, senders={"telegram": self.tg})
        self.org.outreach.imap.imap_factory = FakeIMAP

    def test_inquiry_becomes_warm_lead(self):
        FakeIMAP.inbox = [mail("Sunita Rao <principal@school.example.org>", "Workshop for our Class 8?",
                               "Hello, we'd love a STEM workshop for our students. Can we talk?"),
                          mail("news@edtech.example.com", "Weekly newsletter", "Top 10 tools this week")]
        counts = self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        self.assertEqual(counts.get("inquiries"), 1)
        lead = self.org.outreach.by_email("principal@school.example.org")
        self.assertEqual((lead.stage, lead.kind, lead.source), (Stage.REPLIED, "inbound", "inbox"))
        h = self.org.handoffs.active()[0]
        self.assertEqual(h.title, "Reply to Sunita Rao at school.example.org")
        self.assertIn("[Add dates", h.copy[1][1])
        self.assertTrue(any("not from leads" in t and "Weekly newsletter" in t for _, t, _ in self.tg.sent))
        self.assertFalse(any("Workshop for our Class 8" in t for _, t, _ in self.tg.sent if "not from leads" in t))

    def test_brief_warns_when_lane_stuck(self):
        job = self.org.lane.submit("strategy.weekly", "x", "y", Sensitivity.INTERNAL)
        job.created_at = datetime.now(timezone.utc) - timedelta(hours=30)
        text = compose(self.org.brief_data("dhruva", datetime.now(timezone.utc)), model_available=False)
        self.assertIn("waited for your Claude lane", text)


if __name__ == "__main__":
    unittest.main()
