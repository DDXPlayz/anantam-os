"""The morning brief lists real deadlines: opportunities closing soon and the person's own jobs."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.pa.brief import compose
from app.wiring import build_org
from app.workflows.handoffs import Handoff
from tests.test_e2e_loop import ENV, FakeSender


class TestBriefDeadlines(unittest.TestCase):
    def test_deadlines_and_jobs(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        now = datetime.now(timezone.utc)
        soon = (now + timedelta(days=2)).date().isoformat()
        later = (now + timedelta(days=30)).date().isoformat()
        o1 = org.opportunities.add({"name": "Science Fair", "url": "https://a.example.org", "deadline": soon},
                                   "test", now.date())
        o2 = org.opportunities.add({"name": "Far Award", "url": "https://b.example.org", "deadline": later},
                                   "test", now.date())
        org.opportunities.suggest(o1)
        org.opportunities.suggest(o2)
        org.handoffs.create(Handoff("Reply to Priya", "x", ["a"], "leads.handle", "lead:1",
                                    due=(now + timedelta(days=1)).date()))
        text = compose(org.brief_data("dhruva", now), model_available=False)
        deadlines = text.split("Deadlines and your jobs")[1].split("\n\n")[0]
        self.assertIn("Science Fair: closes", deadlines)
        self.assertNotIn("Far Award", deadlines)
        self.assertIn("Opportunity: Far Award (other)", text)          # still in decisions, one line each
        self.assertIn("Your job: Reply to Priya", text)
        self.assertNotIn("Your job", compose(org.brief_data("ravi", now), model_available=False))


if __name__ == "__main__":
    unittest.main()
