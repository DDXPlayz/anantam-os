"""PR and publicity: a confirmed session becomes a blog story and press note, approved, then handed over."""
import unittest
from datetime import datetime, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.events import Event
from app.core.facts import Fact, Sensitivity
from app.departments.pr import parse_story
from app.wiring import build_org
from tests.test_developer import build, lane_answer
from tests.test_e2e_loop import FakeSender

STORY = """TITLE: Wind tunnel racers at the Sector 15 school
BLOG:
Today 26 students at the Sector 15 NGO school designed, built and tested wind tunnel racers. They learnt how
shape changes speed, and kept improving their cars after every run. Schools and supporters: get in touch.
PRESS NOTE:
26 students in Delhi NCR built wind tunnel racers with Anantam, a student-led STEM nonprofit."""


def confirmed_session(org, subject="activity:s15"):
    for kind, value in (("participant_count", 26), ("description", "Sector 15 NGO school, wind tunnel racers")):
        f = org.facts.add(Fact(subject=subject, kind=kind, value=value, source="report", writer="dhruva",
                               sensitivity=Sensitivity.INTERNAL))
        org.facts.verify(f.id, "dhruva", human=True)
    org.events.publish(Event(type="activity.confirmed", source="pa", subjects=(subject,)))
    org.pr.daily(datetime.now(timezone.utc))
    org.deliver()


def take(org, kind):
    job = next(j for j in org.lane.queued() if j.kind == kind)
    org.lane.jobs[job.id].status = type(job.status).CLAIMED
    org.lane.complete(job.id, STORY if kind == "pr.story" else "INSTAGRAM:\n26 students raced today.")
    org.deliver()
    return job


class TestPR(unittest.TestCase):
    def test_session_to_story_to_approval_to_handoff(self):
        org, tg, env = build()
        confirmed_session(org)
        job = take(org, "pr.story")
        self.assertIn("participant count: 26", job.context)
        self.assertIn("No children's names", job.instructions)
        story = org.pr.stories["activity:s15"]
        self.assertEqual(story.status, "pending")
        card = org.desk.requests[story.request_id]
        self.assertEqual((card.action.kind, card.action.channel), ("post", "blog"))
        self.assertIn("PRESS NOTE", card.draft)
        self.assertEqual(card.drafted_by, "ai:pr (Claude lane)")
        org.desk.handle_button("dhruva", f"approve:{story.request_id}")
        org.deliver()
        self.assertEqual(story.status, "approved")
        h = [h for h in org.handoffs.active() if h.source == f"pr:{story.request_id}"]
        self.assertEqual(len(h), 1)                        # PR's own job, not the publisher's generic one
        self.assertEqual([c[0] for c in h[0].copy], ["Title", "Blog post", "Press note"])
        self.assertNotIn(story.request_id, org.publisher.published)
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.assertEqual(org2.pr.stories["activity:s15"].status, "approved")

    def test_invented_number_is_refused(self):
        org, tg, _ = build()
        confirmed_session(org)
        job = next(j for j in org.lane.queued() if j.kind == "pr.story")
        org.lane.jobs[job.id].status = type(job.status).CLAIMED
        org.lane.complete(job.id, STORY.replace("26 students in Delhi", "400 students in Delhi"))
        self.assertEqual(org.pr.stories["activity:s15"].status, "unusable")
        self.assertIn("verified fact", org.pr.errors[-1])

    def test_one_story_every_few_days_and_chat(self):
        org, tg, _ = build()
        confirmed_session(org, "activity:a")
        confirmed_session(org, "activity:b")
        self.assertEqual([j.kind for j in org.lane.queued()].count("pr.story"), 1)
        say = lambda text: org.dispatcher.handle(InboundMessage("telegram", "100", text=text))  # noqa: E731
        self.assertIn("On it", say("blog"))                # asked for: the latest session gets one too
        self.assertIn("already being written", say("blog"))
        self.assertIn("2 writing", say("pr status"))

    def test_no_verified_facts_no_story(self):
        org, tg, _ = build()
        org.events.publish(Event(type="activity.confirmed", source="pa", subjects=("activity:empty",)))
        org.pr.daily(datetime.now(timezone.utc))
        self.assertFalse([j for j in org.lane.queued() if j.kind == "pr.story"])

    def test_parse_story(self):
        p = parse_story(STORY)
        self.assertEqual(set(p), {"title", "blog", "press note"})


if __name__ == "__main__":
    unittest.main()


OPP_RESULT = ("OPP: INSPIRE-MANAK 2027 | competition | https://www.inspireawards-dst.gov.in/ | none | Classes 6-10, "
              "nominated by schools | no | 9 | Partner schools can nominate session ideas\n"
              "OPP: Big CSR Grant | grant | https://csr.example.org/grant | 2099-01-31 | Registered NGOs | yes | 8 | "
              "Funds STEM labs\n"
              "OPP: Old Award | award | https://old.example.org | 2001-01-01 | Anyone | no | 9 | closed\n"
              "Some chatter the parser must ignore")


class TestOpportunityResearch(unittest.TestCase):
    def test_claude_research_becomes_cards_only_for_what_fits(self):
        org, tg, _ = build()
        org.opportunities.scout(datetime.now(timezone.utc))
        job = next(j for j in org.lane.queued() if j.kind == "opportunity.research")
        self.assertIn("official page", job.instructions)
        self.assertIsNone(org.opportunities.research(datetime.now(timezone.utc)))   # one at a time
        lane_answer(org, "opportunity.research", OPP_RESULT)
        names = sorted(o.name for o in org.opportunities.items.values())
        self.assertEqual(names, ["Big CSR Grant", "INSPIRE-MANAK 2027"])          # the closed one is dropped
        suggested = [o.name for o in org.opportunities.items.values() if o.status.value == "suggested"]
        self.assertEqual(suggested, ["INSPIRE-MANAK 2027"])                          # not registered yet
        self.assertTrue(any("INSPIRE-MANAK" in t for to, t, b in tg.sent if b))
