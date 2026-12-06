"""What the 6 Dec PC trial showed in real drafts: a stray 'Subject:' line, a double greeting, an extra blank
line in campaigns, and stand-in text labelled as the Claude lane's."""
import unittest

from app.departments.outreach import clean_email_body, parse_campaign
from app.workflows.lane import ClaudeLane
from app.core.facts import Sensitivity


class TestDraftCleanup(unittest.TestCase):
    def test_subject_line_is_dropped(self):
        self.assertEqual(clean_email_body("Subject: Let's Connect!\n\nHi Priya,\nThanks."), "Hi Priya,\nThanks.")
        self.assertEqual(clean_email_body("**Subject:** Call\nHi Priya"), "Hi Priya")
        self.assertEqual(clean_email_body("Hi Priya,\nThe subject: kits."), "Hi Priya,\nThe subject: kits.")

    def test_campaign_body_keeps_its_own_spacing(self):
        parts = parse_campaign("SUBJECT: Kits for {org}\nBODY:\nHi {first_name},\n\n{why_line} We're Anantam.\n"
                               "FOLLOWUP1:\nHi again.\nFOLLOWUP2: Last note.")
        self.assertEqual(parts["BODY"], "Hi {first_name},\n\n{why_line} We're Anantam.")
        self.assertEqual(parts["SUBJECT"], "Kits for {org}")
        self.assertEqual(parts["FOLLOWUP2"], "Last note.")

    def test_who_wrote_a_lane_result_is_kept(self):
        lane = ClaudeLane()
        job = lane.submit("x.y", "do it", "ctx", Sensitivity.INTERNAL)
        self.assertEqual(lane.complete(job.id, "done", written_by="trial stand-in").written_by, "trial stand-in")


class TestWhyLine(unittest.TestCase):
    def test_second_greeting_is_dropped(self):
        from types import SimpleNamespace

        from app.departments.outreach import Outreach
        from app.router.policy import CallResult

        class R:
            def call(self, *a, **k):
                return CallResult(output="Dear Example Foundation, we note that you fund STEM labs in Delhi.",
                                  route="r", model="m")
        lead = SimpleNamespace(org="Example Foundation", why_fit="Funds STEM labs in Delhi")
        self.assertEqual(Outreach.why_line(SimpleNamespace(router=R()), lead),
                         "We note that you fund STEM labs in Delhi.")


if __name__ == "__main__":
    unittest.main()
