"""The trial's per-department check: with well-formed answers, every department turns its work into something
real (cards, campaigns, stories, opportunities), and the check says so department by department."""
import os
import tempfile
import unittest

import httpx

from app.trial import Trial, trial_environment
from tests.test_developer import STRATEGY
from tests.test_engine import REVIEW
from tests.test_growth import CAMPAIGN
from tests.test_pr import OPP_RESULT, STORY
from tests.test_trends import RESULT as TRENDS
from tests.test_trial import ai

LEADS = ("LEAD: Real Org Foundation | csr@realorg.example | csr | Funds STEM labs in Delhi | "
         "https://realorg.example/csr\n"
         "LEAD: Maker Trust | grants@maker.example | foundation | Grants for hands-on science | "
         "https://maker.example/grants")

# The plan for the trial: no numbers (the trial's only verified number is 26 students).
PLAN = """DAY: MON
TYPE: behind-the-scenes
POST:
Before every session our team tests each racer kit so students can focus on building. #STEMForAll #Anantam
---
DAY: WED
TYPE: curiosity
POST:
Why do some cars cut through the wind? Shape matters more than you think. #STEM #LearningByDoing
---"""

ANSWERS = {"strategy": STRATEGY, "growth.review": REVIEW, "outreach.campaign": CAMPAIGN, "social.plan": PLAN,
           "pr.story": STORY, "social.trends": TRENDS, "growth.leads": LEADS,
           "opportunity.research": OPP_RESULT,
           "critic": "VERDICT: Clear mission.\nIDEAS TO DISCUSS:\n- A racing challenge",
           "social.caption": "INSTAGRAM:\n26 students raced their wind tunnel cars today.\n#STEMForAll\n\n"
                             "COVER:\nRace day",
           "opportunity.pack": "Q: Describe your organisation\nA: A student-led STEM nonprofit.\n"
                               "Q: Documents to keep ready\nA: [ID proof]"}


def lane(job):
    return next((v for k, v in ANSWERS.items() if job.kind.startswith(k)), "Done.")


class TestTrialDepartments(unittest.TestCase):
    def test_every_department_reports_real_work(self):
        env = trial_environment({"GROQ_API_KEY": "test"}, os.path.join(tempfile.mkdtemp(), "aos.db"))
        t = Trial(env, client=httpx.Client(transport=httpx.MockTransport(ai)), lane_runner=lane, lane_jobs=40)
        t.run()
        self.assertEqual([(st["title"], st["error"]) for st in t.steps if st["error"]], [])
        checks = {name: (status, detail) for name, status, detail in t.department_checks()}
        not_working = {k: v for k, v in checks.items() if v[0] not in ("WORKS", "BY DESIGN")}
        # A fresh install has no spare face-safe photos for planned posts, and no Instagram account for the
        # analyst; the check must say so instead of pretending. Everything else must really work.
        self.assertIn("no face-safe archive photo", checks["Content planner"][1])
        self.assertEqual(set(not_working) - {"Analyst", "Content planner"}, set(), not_working)
        self.assertIn("## Departments", t.report())


if __name__ == "__main__":
    unittest.main()
