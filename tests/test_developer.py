"""Self-expansion through approval: strategist spots a gap -> founder approves -> Claude Code builds -> person steps."""
import os
import tempfile
import unittest
from datetime import datetime, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.developer import parse_build
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender

STRATEGY = """CAMPAIGN: Open a LinkedIn page
GOAL: 200 followers from CSR and education professionals in 2 months
CHANNELS: LinkedIn
WHY NOW: Partners look for organisations on LinkedIn, and Anantam has no page.
FIRST STEP: Draft the page text and five launch posts.
TYPE: pipeline
---
CAMPAIGN: Parents' showcase reel
GOAL: 2,000 views
CHANNELS: Instagram
WHY NOW: Consented photos are available.
FIRST STEP: Draft a reel script.
TYPE: campaign"""

BUILT = """SUMMARY: Added a LinkedIn pipeline that drafts formal posts and publishes through Buffer after approval.
BRANCH: pipeline/linkedin
TESTS: passed (231)
HANDOFF:
- Create the Anantam LinkedIn page using the text in the doc
- Connect the page to Buffer and put the Buffer key in the secret file"""


def build():
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
               TEAM_IDS=ENV["TEAM_IDS"] + ",telegram:400=meera", TEAM_ROLES=ENV["TEAM_ROLES"] + ",meera=co_manager")
    tg = FakeSender()
    return build_org(Settings(), env=env, senders={"telegram": tg}), tg, env


def lane_answer(org, kind, text):
    job = org.lane.claim_next()
    assert job is not None and job.kind == kind, job
    org.lane.complete(job.id, text)
    org.deliver()
    return job


class TestDeveloper(unittest.TestCase):
    def test_strategist_gap_to_pipeline_to_person(self):
        org, tg, env = build()
        org.strategist.weekly(datetime.now(timezone.utc))
        lane_answer(org, "strategy.weekly", STRATEGY)
        cards = [t for to, t, b in tg.sent if b and to == "100"]
        self.assertTrue(any("Founder only" in t and "New pipeline: Open a LinkedIn page" in t for t in cards))
        self.assertTrue(any("Campaign: Parents' showcase reel" in t for t in cards))
        pipe = next(iter(org.developer.cards.values()))
        self.assertIn("can't approve", org.desk.handle_button("meera", f"approve:{pipe.request_id}"))
        org.desk.handle_button("dhruva", f"approve:{pipe.request_id}")
        self.assertEqual(pipe.status, "building")
        job = lane_answer(org, "developer.build", BUILT)
        self.assertIn("pipeline/open-a-linkedin-page", job.instructions)
        self.assertIn("Do NOT push, deploy", job.instructions)
        self.assertEqual((pipe.status, pipe.branch), ("built", "pipeline/linkedin"))
        self.assertTrue(any("Pipeline built: Open a LinkedIn page" in t for _, t, _ in tg.sent))
        h = [h for h in org.handoffs.active() if h.source == f"pipeline:{pipe.id}"][0]
        self.assertEqual(h.steps[0], "Create the Anantam LinkedIn page using the text in the doc")
        self.assertEqual(h.needs, "accounts.open")
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.assertEqual(next(iter(org2.developer.cards.values())).status, "built")

    def test_chat_commands(self):
        org, tg, _ = build()
        say = lambda chat, text: org.dispatcher.handle(InboundMessage("telegram", chat, text=text))  # noqa: E731
        self.assertIn("Only the founder", say("400", "new pipeline: X | social | y"))
        self.assertIn("Proposal card sent", say("100", "new pipeline: YouTube Shorts | social | Repurpose reels"))
        self.assertIn("YouTube Shorts (social): proposed", say("100", "pipelines"))
        self.assertIn("critic will review", say("100", "critique"))
        job = org.lane.claim_next()
        self.assertEqual(job.kind, "critic.review")
        self.assertIn("never schedule", job.instructions)

    def test_critic_notes_reach_founder(self):
        org, tg, _ = build()
        org.critic.request()
        lane_answer(org, "critic.review", "VERDICT: Solid start, generic kit.\nIDEAS TO DISCUSS:\n- A racing challenge")
        self.assertTrue(any("for discussion" in t and "generic kit" in t for to, t, _ in tg.sent if to == "100"))
        self.assertEqual(org.facts.current("org:anantam", "critique").writer, "ai:critic (Claude lane)")

    def test_decline(self):
        org, tg, _ = build()
        c = org.developer.propose("TikTok", "social", "Short videos")
        org.desk.handle_button("dhruva", f"reject:{c.request_id}")
        self.assertEqual(c.status, "declined")
        self.assertEqual(org.lane.queued(), [])

    def test_parse_build(self):
        r = parse_build(BUILT)
        self.assertEqual(r["branch"], "pipeline/linkedin")
        self.assertEqual(len(r["handoff"]), 2)


if __name__ == "__main__":
    unittest.main()
