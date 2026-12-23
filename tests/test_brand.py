"""One place says who Anantam is: no racing-era wording left in the code, and a change in settings reaches every
department's instructions."""
import re
import unittest
from pathlib import Path
from unittest import mock

from app import config
from app.channels.model import InboundMessage
from app.config import Settings
from app.pa import brain
from app.wiring import build_org
from app.wiring_growth import org_context
from tests.test_developer import ENV
from tests.test_e2e_loop import FakeSender

ABOUT = "a team that lends telescopes to village libraries"


def org_about():
    s = Settings(about=ABOUT, short="telescope library", hashtags="#LookUp #Test")
    return build_org(s, env=dict(ENV, AOS_NO_ROUTER="1"), senders={"telegram": FakeSender()})


class TestBrand(unittest.TestCase):
    def test_no_racing_era_wording_in_the_code(self):
        old = re.compile(r"racing|f1 in schools|stem racing|arduino", re.I)
        app = Path(config.__file__).parent
        hits = [f"{p.relative_to(app)}: {line.strip()[:80]}" for p in app.rglob("*.py")
                if p.name not in ("demo.py", "trial.py") for line in p.read_text(encoding="utf-8").splitlines()
                if old.search(line)]
        self.assertEqual(hits, [])

    def test_no_default_handle_and_empty_env_lines_mean_unset(self):
        self.assertIsNone(Settings().instagram_handle)
        with mock.patch.dict("os.environ", {"ORG_ABOUT": "  "}):
            self.assertEqual(config._env("ORG_ABOUT", config.ABOUT), config.ABOUT)
        with mock.patch.dict("os.environ", {"ORG_ABOUT": ABOUT}):
            self.assertEqual(config._env("ORG_ABOUT", config.ABOUT), ABOUT)

    def test_every_department_uses_the_settings(self):
        org = org_about()
        self.assertIn(ABOUT, org_context(org))
        for channel in ("instagram", "linkedin", "x"):
            self.assertIn(ABOUT, org.social.prompt_for(channel))
        self.assertIn("#LookUp", org.social.template(None))
        org.dispatcher.handle(InboundMessage("telegram", "100", text="campaign: Hello | csr | 3 calls"))
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        org.strategist.weekly(now)
        org.trends.weekly(now)
        org.opportunities.research(now)
        jobs = {j.kind: j for j in org.lane.jobs.values()}
        for kind in ("outreach.campaign", "strategy.weekly", "social.trends", "opportunity.research"):
            self.assertIn(ABOUT, jobs[kind].instructions, kind)
        self.assertIn('sign off as "Team Anantam"', jobs["outreach.campaign"].instructions)
        self.assertIn("{first_name}", jobs["outreach.campaign"].instructions)
        self.assertIsNotNone(brain.research(None, "x", org.settings))
        for j in jobs.values():                                 # {org} is a real placeholder in outreach emails
            self.assertNotRegex(j.instructions, r"\{(about|short|style|signoff)\}")


if __name__ == "__main__":
    unittest.main()
