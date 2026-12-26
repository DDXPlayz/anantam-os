"""The trial run drives the real organisation end to end; here with a fake AI and a fake Claude lane."""
import json
import os
import tempfile
import unittest

import httpx

from app.trial import NEVER, Trial, trial_environment
from tests.test_growth import CAMPAIGN


def ai(request):
    if not request.headers.get("content-type", "").startswith("application/json"):
        return httpx.Response(200, json={"text": "ok"})
    body = json.loads(request.content)
    system = body.get("messages", [{}])[0].get("content", "") if body.get("messages") else ""
    out = "other" if "Reply with one word" in system else "A real-sounding answer."
    return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})


def lane(job):
    if job.kind == "outreach.campaign":
        return CAMPAIGN
    if job.kind == "social.caption":
        return "INSTAGRAM:\n26 students raced their wind tunnel cars today.\n#STEMForAll\n\nCOVER:\nRace day"
    return "Done."


class TestTrial(unittest.TestCase):
    def setUp(self):
        base = {"GROQ_API_KEY": "test", "TELEGRAM_BOT_TOKEN": "real", "IG_ACCESS_TOKEN": "real",
                "OUTREACH_MAILBOXES": "a@b:c"}
        self.env = trial_environment(base, os.path.join(tempfile.mkdtemp(), "aos.db"))

    def test_environment_drops_every_real_channel(self):
        for k in NEVER:
            self.assertNotIn(k, self.env)
        self.assertEqual(self.env["OUTREACH_EMAIL"], "trial@anantam.invalid")

    def test_a_trial_day_runs_and_reports(self):
        t = Trial(self.env, client=httpx.Client(transport=httpx.MockTransport(ai)), lane_runner=lane, lane_jobs=20)
        t.run()
        failed = [(st["title"], st["error"]) for st in t.steps if st["error"]]
        self.assertEqual(failed, [])
        self.assertTrue(t.org.router.log, "the real router answered calls")
        self.assertTrue(any(j["kind"] == "social.caption" for j in t.lane_done))
        report = t.report()
        self.assertIn("## Morning brief", report)
        self.assertIn("## Drafts and who wrote them", report)
        # Nothing reached a real person: every chat went to the two trial team ids.
        self.assertFalse({to for to, _, _ in t.tg.sent} - {"1001", "1002"})

    def test_without_the_lane_the_fallbacks_still_carry_the_day(self):
        """What the founder saw on 5 Dec: lane off, so no post, no emails, no call. Now the timeouts' free-model
        fallbacks write the post, and a marked stand-in campaign lets sending, sorting and calls run."""
        from app.trial import MemorySMTP
        t = Trial(self.env, client=httpx.Client(transport=httpx.MockTransport(ai)), lane_runner=None)
        t.run()
        self.assertEqual([st["title"] for st in t.steps if st["error"]], [])
        self.assertTrue(MemorySMTP.sent, "the stand-in campaign went to the in-memory mailbox")
        self.assertTrue(any("trial stand-in" in j.get("result", "") for j in t.lane_done))
        self.assertTrue(any(r.action.kind == "post" for r in t.org.desk.requests.values()),
                        "the post request was written by a free model after its timeout")
        self.assertTrue(any(ld.meeting_at for ld in t.org.outreach.leads.values()), "a lead picked a call time")


if __name__ == "__main__":
    unittest.main()
