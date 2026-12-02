"""Claude writes the posts (via the lane); each platform checked against verified facts; free fallback on timeout."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.social import parse_sections
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender

GOOD = """INSTAGRAM:
24 young engineers tested their balsa racers today. Sketch, build, test, improve.
#STEMForAll #Anantam

LINKEDIN:
Today 24 students from a partner school built and tested racing cars with Anantam.
If your organisation backs hands-on STEM in Delhi NCR, let's connect.
#STEMEducation #CSR #Anantam"""


def build(extra=None):
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
               SOCIAL_WRITER="claude", SOCIAL_EXTRA_CHANNELS="linkedin", **(extra or {}))
    tg = FakeSender()
    org = build_org(Settings(), env=env, senders={"telegram": tg})
    org.dispatcher.handle(InboundMessage("telegram", "100", text="programme: Arduino racing-car challenge, 6 weeks"))
    org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
    org.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 24 students"))
    org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
    return org, tg, env


class TestClaudePosts(unittest.TestCase):
    def test_waits_for_claude_then_cards_per_platform(self):
        org, tg, _ = build()
        self.assertEqual(org.desk.pending(), [])                # nothing until Claude writes it
        job = org.lane.claim_next()
        self.assertEqual(job.kind, "social.caption")
        self.assertIn("INSTAGRAM:\n<post>\nLINKEDIN:\n<post>", job.instructions)
        self.assertIn("participant count: 24", job.context)
        self.assertIn("Arduino racing-car challenge", job.context)     # the programme in the founder's words
        org.lane.complete(job.id, GOOD)
        by = {r.action.channel: r for r in org.desk.pending()}
        self.assertTrue(by["instagram"].draft.startswith("24 young engineers"))
        self.assertIn("let's connect", by["linkedin"].draft)
        self.assertEqual(by["instagram"].drafted_by, "ai:social (claude)")

    def test_ungrounded_claude_text_falls_back_for_that_platform(self):
        org, tg, _ = build()
        job = org.lane.claim_next()
        org.lane.complete(job.id, GOOD.replace("24 young engineers", "40 young engineers"))
        by = {r.action.channel: r for r in org.desk.pending()}
        self.assertEqual(by["instagram"].drafted_by, "ai:social (template)")
        self.assertEqual(by["linkedin"].drafted_by, "ai:social (claude)")

    def test_timeout_uses_free_model(self):
        org, tg, env = build()
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": FakeSender()})   # restart keeps the wait
        self.assertEqual(len(org2.social.waiting), 1)
        self.assertEqual(org2.social.expire_waiting(datetime.now(timezone.utc) + timedelta(hours=1)), 0)
        self.assertEqual(org2.social.expire_waiting(datetime.now(timezone.utc) + timedelta(hours=19)), 1)
        self.assertEqual({r.action.channel for r in org2.desk.pending()}, {"instagram", "linkedin"})
        self.assertIsNone(org2.lane.claim_next())                 # the stale job won't run later

    def test_parse_sections(self):
        self.assertEqual(set(parse_sections(GOOD)), {"instagram", "linkedin"})


class TestBilingual(unittest.TestCase):
    def test_hindi_instruction_and_devanagari_numbers_grounded(self):
        from app.departments.social import grounded
        org, tg, _ = build({"SOCIAL_HINDI": "1"})
        job = org.lane.claim_next()
        self.assertIn("natural Hindi (Devanagari)", job.instructions)
        self.assertTrue(grounded("२४ विद्यार्थियों ने आज रेसिंग कार बनाई", {24}))
        self.assertFalse(grounded("४० विद्यार्थी", {24}))


if __name__ == "__main__":
    unittest.main()
