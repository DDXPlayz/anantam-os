"""Plain sentences and where they go. What must NOT start anything matters as much as what must."""
import json
import unittest

import httpx

from app.config import Settings
from app.pa.intents import ask_model, recognise
from app.router.adapters import build_router
from app.workflows.work import Capability, done
from tests.test_e2e_loop import ENV

STARTS = {
    "make an instagram post about our robotics workshop": "social.post",
    "I need an Instagram post for Children's Day": "social.post",
    "can you do a post on recycled bottle cars for insta": "social.post",
    "plan next week's posts": "social.plan",
    "Please find grants we can apply for": "opportunities.find",
    "any competitions we should enter?": "opportunities.find",
    "find us sponsors for STEM kits": "sponsorship.start",
    "reach out to schools in Noida for partnerships": "partnerships.start",
    "who should we partner with?": "partnerships.find",
    "write an email to CSR teams asking for Arduino kits": "outreach.campaign",
    "draft a thank you email to Acme": "outreach.email",
    "send a thank you note to the principal": "outreach.email",
    "write a press release about our hackathon": "pr.story",
    "get us some press coverage": "pr.angles",
    "how did our posts do last week?": "analyst.report",
    "give me honest feedback on our programme": "critic.review",
    "build a LinkedIn pipeline": "developer.pipeline",
    "draft a social media strategy for January": "strategist.plan",
    "increase our visibility over the next month": "goal",
    "what are we working on?": "ask.work",
    "what did we decide last week?": "ask.decisions",
}
STARTS_NOTHING = (
    "maybe we should find sponsors one day",                       # thinking aloud
    "I was thinking we could make a post about bottles",
    "don't make a post about the workshop",                        # said not to
    "stop looking for sponsors",
    "we should find sponsors",                                     # a proposal, not a request
    "session done, 30 kids, they built robots",                    # a report
    "decided: we partner with schools only",                       # a decision to read back
    "notes: find grants for the club",                             # a typed command
    "I love this post about robots",
    "the sponsors we found were great",
    "schedule three workshops next month",                         # programmes are the founder's
    "plan our sessions for January",
    "hi",
)


class TestRules(unittest.TestCase):
    def test_requests_reach_the_right_department(self):
        for text, action in STARTS.items():
            with self.subTest(text):
                got = recognise(text)
                self.assertEqual(got.action if got else None, action)

    def test_thinking_aloud_reports_and_refusals_start_nothing(self):
        for text in STARTS_NOTHING:
            with self.subTest(text):
                self.assertIsNone(recognise(text))

    def test_a_post_keeps_its_topic_and_channel(self):
        got = recognise("make a linkedin post about our first showcase")
        self.assertEqual(got.params, {"topic": "our first showcase", "channel": "linkedin"})


class TestModelFallback(unittest.TestCase):
    CAPS = {"critic.review": Capability("critic.review", "critic", "give feedback", (), lambda w, i: done("x"), None,
                                        {"about": "what to look at"})}

    def ask(self, answer, status=200):
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
            status, json={"choices": [{"message": {"content": answer}}]})))
        router = build_router(Settings(), env=ENV, client=client, claude_lane_active=False)
        return ask_model(router, "look hard at the deck", self.CAPS, "Anantam")

    def test_only_a_known_action_with_its_parameters_counts(self):
        ok = json.dumps({"action": "critic.review", "params": {"about": "the deck", "sudo": "yes"}})
        self.assertEqual(self.ask("Sure!\n" + ok).params, {"about": "the deck"})
        for bad in ('{"action": "delete.everything", "params": {}}', '{"action": "critic.review", "params": {}}',
                    '{"action": "none"}', "critic.review", "[1, 2]", "{broken"):
            with self.subTest(bad):
                self.assertIsNone(self.ask(bad))

    def test_no_ai_is_no_answer(self):
        self.assertIsNone(self.ask("x", status=500))
        self.assertIsNone(ask_model(None, "look hard at the deck", self.CAPS, "Anantam"))


if __name__ == "__main__":
    unittest.main()
