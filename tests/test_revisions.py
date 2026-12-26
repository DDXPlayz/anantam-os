"""'Change' with a note produces a new draft: by Claude or a free model, fact-checked, back as a new card."""
import json
import os
import tempfile
import unittest

import httpx

from app.channels.model import InboundMessage
from app.config import Settings
from app.router.adapters import build_router
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender
from tests.test_growth import CAMPAIGN


def build(rewrite=None, extra=None):
    def ai(request):
        body = json.loads(request.content)
        out = rewrite if "Rewrite this social media post" in body["messages"][0]["content"] else "ok"
        return httpx.Response(200, json={"choices": [{"message": {"content": out or "ok"}}]})
    env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), **(extra or {}))
    if rewrite is None:
        env["AOS_NO_ROUTER"] = "1"
    router = None if rewrite is None else build_router(
        Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(ai)), claude_lane_active=False)
    tg = FakeSender()
    org = build_org(Settings(), env=env, router=router, senders={"telegram": tg})
    return org, tg


def say(org, text="", button=None):
    r = org.dispatcher.handle(InboundMessage("telegram", "100", text=text, button_reply=button))
    org.deliver()
    return r


def report(org):
    say(org, "session done, 26 students")
    say(org, "yes")
    return org.desk.pending()[0]


class TestRevisions(unittest.TestCase):
    def test_free_model_rewrite_becomes_new_card(self):
        org, tg = build("26 makers raced today. Short and sweet. #Anantam")
        first = report(org)
        say(org, button=f"changes:{first.id}")
        say(org, "make it shorter")
        new = [r for r in org.desk.pending() if r.id != first.id][0]
        self.assertEqual(new.draft, "26 makers raced today. Short and sweet. #Anantam")
        self.assertEqual(new.drafted_by, "ai:social (revised)")
        self.assertEqual(new.action.fact_claims, first.action.fact_claims)
        self.assertEqual(first.status.value, "changes_requested")

    def test_rewrite_with_new_number_rejected(self):
        org, tg = build("40 makers raced today! #Anantam")
        first = report(org)
        say(org, button=f"changes:{first.id}")
        say(org, "make it punchier")
        back = org.desk.pending()                                       # the first draft comes back, not lost
        self.assertEqual([r.draft for r in back], [first.draft])
        self.assertTrue(any("isn't confirmed" in t for _, t, _ in tg.sent))

    def test_claude_rewrite_via_lane(self):
        org, tg = build(None, {"SOCIAL_WRITER": "claude"})
        say(org, "session done, 26 students")
        say(org, "yes")
        cap = org.lane.claim_next()
        org.lane.complete(cap.id, "INSTAGRAM:\n26 students raced balsa cars today. #STEMForAll")
        first = org.desk.pending()[0]
        say(org, button=f"changes:{first.id}")
        say(org, "add a line about the wind tunnel")
        job = org.lane.claim_next()
        self.assertEqual(job.kind, "social.revise")
        self.assertIn("add a line about the wind tunnel", job.context)
        org.lane.complete(job.id, "26 students raced balsa cars and tested them in a wind tunnel. #STEMForAll")
        new = [r for r in org.desk.pending() if r.id != first.id][0]
        self.assertIn("wind tunnel", new.draft)
        self.assertEqual(new.drafted_by, "ai:social (revised by Claude)")

    def test_no_ai_shortens_by_rule(self):
        org, tg = build(None)
        first = report(org)
        say(org, button=f"changes:{first.id}")
        say(org, "shorter please")
        new = org.desk.pending()[0]
        self.assertLess(len(new.draft.split()), len(first.draft.split()))
        self.assertIn("26", new.draft)
        self.assertEqual((new.replaces, new.drafted_by), (first.id, "ai:social (changed by rules)"))

    def test_what_rules_cannot_do_brings_the_draft_back(self):
        org, tg = build(None)
        first = report(org)
        say(org, button=f"changes:{first.id}")
        say(org, "make it sound like a poem")
        self.assertEqual([r.draft for r in org.desk.pending()], [first.draft])
        self.assertTrue(any("couldn't do that without AI" in t for _, t, _ in tg.sent))

    def test_busy_ai_waits_and_is_tried_again_once_said(self):
        org, tg = build("26 makers raced. #Anantam")
        first = report(org)
        real, org.router.call = org.router.call, lambda *a, **k: None
        say(org, button=f"changes:{first.id}")
        say(org, "make it sound like a poem")
        retry = next(j for j in org.scheduler.jobs if j.name == "revision_retry")
        retry.run(None)
        self.assertEqual(sum("try again within the hour" in t for _, t, _ in tg.sent), 1)
        org.router.call = real
        retry.run(None)
        self.assertEqual(org.desk.pending()[0].draft, "26 makers raced. #Anantam")

    def test_campaign_change_goes_back_to_claude(self):
        org, tg = build(None)
        say(org, "campaign: Kits | csr | 3 calls")
        job = org.lane.claim_next()
        org.lane.complete(job.id, CAMPAIGN)
        org.deliver()
        req = [r for r in org.desk.pending() if r.action.kind == "email"][0]
        say(org, button=f"changes:{req.id}")
        say(org, "mention we're student-led in the first line")
        job = org.lane.claim_next()
        self.assertEqual(job.kind, "outreach.campaign")
        self.assertIn("mention we're student-led", job.context)
        self.assertIn("Previous version", job.context)

    def test_approval_wording_by_kind(self):
        org, tg = build(None)
        o = org.opportunities.add({"name": "X Award", "url": "https://x.example.org"}, "t",
                                  __import__("datetime").date(2026, 12, 1))
        org.opportunities.suggest(o)
        self.assertIn("prepare every answer", say(org, button=f"approve:{o.request_id}"))


if __name__ == "__main__":
    unittest.main()
