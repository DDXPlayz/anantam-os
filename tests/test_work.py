"""The work board (ADR-0019): a plain sentence starts real work in the right department, and its state is always read
from what is really happening. A scripted AI stands in for Claude; everything else is the real system."""
import os
import re
import tempfile
import unittest

import httpx

from app.channels.model import InboundMessage
from app.config import Settings
from app.router.adapters import build_router
from app.wiring import build_org
from app.workflows.work import WorkStatus as S
from tests.test_growth import ENV, FakeSender
from tests.test_post_requests import GOOD as POST

PLAN = """AUDIENCE: school principals in Noida
MESSAGE: Children learn by building, not by watching.
WHY: Schools are planning the new term.
THEMES:
- things children built
- how to start a club
FIRST POST: robots built from scrap
PRESS ANGLE: students teaching students
WRITE TO: school
ASK: one hour to show a session
MEASURE:
- replies"""
ANGLES = """ANGLE 1: Students teach students to build robots | peer teaching is rare here | city newspaper
ANGLE 2: Scrap to robot | cheap materials | education blog
ANGLE 3: Clubs without labs | many schools have none | radio
PRESS NOTE:
Anantam's volunteers help children build working machines from scrap. [Quote from the founder.]"""
LEADS = "LEAD: Green Valley School | office@greenvalley.example | school | runs a science club | https://gv.example/about"
CAMPAIGN = """SUBJECT: An hour of building for {org}
BODY:
Hi {first_name},
{why_line} We help children build working machines. Could we show your team one session?
Anantam
FOLLOWUP1:
Hi {first_name}, a gentle nudge about the session.
FOLLOWUP2:
Hi {first_name}, last note from us. Happy to help any time."""
LETTER = ("SUBJECT: Thank you\nBODY:\nDear Asha,\nThank you for lending us the hall. The children loved "
          "it.\nWarmly, Anantam")
OPP = ("OPP: Maker Grant | grant | https://maker.example/apply | 2027-03-01 | student groups | no | 8 | "
       "pays for tools")
CRITIC = "WEAK SPOTS:\n- the pitch is vague\nVERDICT: Say what you ask for in the first line."
SCRIPT = {"strategy.plan": PLAN, "social.post": POST, "pr.angles": ANGLES, "growth.leads": LEADS,
          "outreach.campaign": CAMPAIGN, "outreach.letter": LETTER, "opportunity.research": OPP,
          "critic.review": CRITIC}


class Base(unittest.TestCase):
    def setUp(self):
        self.env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "aos.db"), SOCIAL_WRITER="claude")
        self.script = dict(SCRIPT)
        self.start()

    def start(self):
        self.tg = FakeSender()
        router = build_router(Settings(), env=self.env, claude_lane_active=True, client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(503))))
        self.org = build_org(Settings(), env=self.env, router=router, senders={"telegram": self.tg})
        self.work = self.org.work

    def restart(self):
        self.org.deliver()
        self.start()

    def say(self, text="", chat="100", button=None):
        r = self.org.dispatcher.handle(InboundMessage("telegram", chat, text=text, button_reply=button))
        self.org.deliver()
        return r or ""

    def ai(self, rounds=8):
        """The scripted AI does every job that waits, and those it causes."""
        did = []
        for _ in range(rounds):
            job = self.org.lane.claim_next()
            if job is None:
                break
            did.append(job.kind)
            self.org.lane.complete(job.id, self.script.get(job.kind, "nothing useful"))
            self.org.deliver()
        return did

    def item(self, wid="W1"):
        return self.work.items[wid]

    def decide(self, rid, verb="approve"):
        return self.say(button=f"{verb}:{rid}")

    def sent_text(self):
        return "\n".join(t for _, t, _ in self.tg.sent)


class TestOneRequestOneThing(Base):
    def test_one_post_request_makes_one_draft_and_one_approval(self):
        self.say("make an Instagram post about our robotics club")
        self.assertEqual([j.kind for j in self.org.lane.jobs.values()], ["social.post"])
        self.assertEqual(self.item().status, S.WITH_AI)
        self.ai()
        cards = [r for r in self.org.desk.requests.values()]
        self.assertEqual([r.action.kind for r in cards], ["post"])
        self.assertEqual(self.item().status, S.NEEDS_APPROVAL)
        self.assertEqual(self.item().refs["request"], cards[0].id)
        self.assertEqual((self.work.goals, self.org.publisher.published), ({}, {}))      # no campaign, nothing out

    def test_after_approval_it_is_done_only_when_a_person_posted_it(self):
        self.say("make an Instagram post about our robotics club")
        self.ai()
        self.decide(self.item().refs["request"])
        for _ in range(3):
            self.org.publisher.tick(self.work.clock()) if hasattr(self.org.publisher, "tick") else None
            self.org.deliver()
        self.assertIn(self.item().status, (S.SCHEDULED, S.NEEDS_PERSON))
        self.assertTrue(self.item().open)

    def test_a_rejected_post_ends_as_cancelled(self):
        self.say("make an Instagram post about our robotics club")
        self.ai()
        self.decide(self.item().refs["request"], "reject")
        self.assertEqual(self.item().status, S.CANCELLED)

    def test_asking_twice_does_not_do_it_twice(self):
        self.say("critique our pitch")
        self.assertIn("already under way as W1", self.say("critique our pitch"))
        self.assertEqual(len(self.work.items), 1)


class TestDepartments(Base):
    def run_one(self, text):
        self.say(text)
        self.ai()
        return self.item()

    def test_strategist(self):
        w = self.run_one("make a strategy to reach more schools")
        self.assertEqual((w.department, w.status, w.result["write_to"]), ("strategist", S.DONE, "school"))
        self.assertIn("Children learn by building", self.sent_text())          # the person gets it
        self.assertIn("Children learn by building", self.say("what's our strategy"))

    def test_pr_ideas_and_no_unproven_number(self):
        w = self.run_one("get us some press coverage")
        self.assertEqual((w.department, w.status), ("pr", S.DONE))
        self.script["pr.angles"] = ANGLES.replace("Anantam's volunteers help", "Anantam has helped 4821")
        self.say("find press coverage for the science day")
        self.ai()
        self.assertEqual(self.item("W2").status, S.FAILED)
        self.assertIn("4821", self.item("W2").error)

    def test_partnership_research_writes_to_nobody(self):
        w = self.run_one("who should we partner with?")
        self.assertEqual((w.department, w.status), ("partnerships", S.DONE))
        self.assertEqual([x["org"] for x in w.result["leads"]], ["Green Valley School"])
        self.assertEqual(self.org.desk.requests, {})

    def test_sponsorship_asks_for_one_standing_approval_first(self):
        self.say("find us sponsors for tool kits")
        w = self.item()
        self.assertEqual((w.department, w.status), ("sponsorship", S.NEEDS_APPROVAL))
        self.assertEqual(self.org.lane.queued(), [])                              # nothing starts before the yes
        self.decide(w.refs["request"], "reject")
        self.assertEqual(self.item().status, S.CANCELLED)

    def test_opportunities(self):
        w = self.run_one("find grants we can apply for")
        self.assertEqual((w.department, w.status), ("opportunities", S.DONE))
        self.assertIn("Maker Grant", w.result["text"])

    def test_critic_tells_the_founder_once(self):
        w = self.run_one("critique our pitch")
        self.assertEqual((w.department, w.status), ("critic", S.DONE))
        self.assertEqual(self.sent_text().count("Say what you ask for in the first line"), 1)

    def test_developer_waits_for_a_yes_and_never_builds_here(self):
        self.say("build a LinkedIn pipeline")
        w = self.item()
        self.assertEqual((w.department, w.status), ("developer", S.NEEDS_APPROVAL))
        self.decide(w.refs["request"])
        self.assertEqual(self.item().status, S.WITH_AI)
        self.assertIn("development session", self.item().note)

    def test_analyst_counts_records_and_says_what_is_missing(self):
        r = self.say("how are our posts doing?")
        self.assertIn("Posts drafted: 0", r)
        self.assertIn("no reach, likes or follower numbers", r)

    def test_one_email_goes_from_request_to_a_job_done_by_hand(self):
        w = self.run_one("write a thank you email to Asha at the hall for lending us the hall")
        self.assertEqual((w.department, w.status), ("outreach", S.NEEDS_APPROVAL))
        self.decide(w.refs["request"])
        self.assertEqual(self.item().status, S.NEEDS_PERSON)                      # no mailbox: said, not faked
        self.assertIn("No email account is connected", self.item().note)
        self.say(button=f"hclaim:{w.refs['handoff']}")
        self.say(button=f"hdone:{w.refs['handoff']}")
        self.assertEqual(self.item().status, S.DONE)

    def test_changes_to_an_email_are_written_again(self):
        w = self.run_one("write a thank you email to Asha for lending us the hall")
        self.decide(w.refs["request"], "changes")
        self.say("mention the children")
        self.assertEqual(self.item().status, S.WITH_AI)
        self.assertIn("mention the children", self.org.lane.queued()[0].context)
        self.ai()
        self.assertEqual(self.item().status, S.NEEDS_APPROVAL)
        self.assertEqual(len(self.org.desk.pending()), 1)


class TestGoal(Base):
    def test_departments_work_together_and_the_goal_survives_restarts(self):
        r = self.say("Arthur, increase Anantam's visibility over the next month")
        self.assertIn("Started as G1", r)
        self.assertEqual([j.kind for j in self.org.lane.queued()], ["strategy.plan"])    # the rest wait for the plan
        self.restart()
        self.assertEqual(self.ai(1), ["strategy.plan"])
        self.assertEqual(sorted(j.kind for j in self.org.lane.queued()), ["growth.leads", "pr.angles", "social.post"])
        post = next(j for j in self.org.lane.queued() if j.kind == "social.post")
        self.assertIn("robots built from scrap", post.context)                    # the plan's topic, handed over
        self.restart()
        self.ai()
        by = {w.step: w for w in self.work.of_goal("G1")}
        self.assertEqual({k: w.status for k, w in by.items()}, {
            "plan": S.DONE, "post": S.NEEDS_APPROVAL, "press": S.DONE, "partners": S.DONE,
            "email": S.NEEDS_APPROVAL, "measure": S.WAITING})
        mail = next(j for j in self.org.lane.jobs.values() if j.kind == "outreach.campaign")
        self.assertIn("Green Valley School", mail.context)                         # who partnerships found
        self.restart()
        self.assertIn("G1", self.say("what are we working on?"))
        self.assertEqual(len(self.org.desk.pending()), 2)
        for r in self.org.desk.pending():
            self.decide(r.id, "reject")
        by = {w.step: w for w in self.work.of_goal("G1")}
        self.assertIn("skip", by["measure"].note)                                  # it asks, it doesn't pretend
        self.say(f"skip {by['post'].id}")
        self.say(f"skip {by['email'].id}")
        self.assertEqual(self.work.goals["G1"].status, "done")
        self.assertIn("organisations found +1", self.say("G1"))
        self.assertEqual(self.sent_text().count("All the work on this is finished"), 1)

    def test_a_failed_plan_holds_the_rest_and_retry_carries_on(self):
        self.script["strategy.plan"] = "Sorry, I can't."
        self.say("increase our visibility")
        self.ai()
        w = self.item("W1")
        self.assertEqual((w.status, w.attempts), (S.FAILED, 2))                    # tried twice, then a person decides
        self.assertIn("retry W1", self.sent_text())
        self.assertEqual({x.status for x in self.work.of_goal("G1")[1:]}, {S.WAITING})
        self.script["strategy.plan"] = PLAN
        self.say("retry W1")
        self.ai(1)
        self.assertEqual(self.item("W1").status, S.DONE)
        self.assertEqual(self.item("W2").status, S.WITH_AI)

    def test_stop_ends_everything_still_open(self):
        self.say("increase our visibility")
        self.assertIn("stopped", self.say("stop G1"))
        self.assertFalse(self.work.open_items())
        self.assertEqual(self.ai(1), ["strategy.plan"])
        self.assertEqual([j.kind for j in self.org.lane.queued()], [])

    def test_approved_weekly_campaign_starts_after_a_restart(self):
        from datetime import datetime, timezone

        from tests.test_lane import GOOD
        self.org.strategist.weekly(datetime.now(timezone.utc))
        self.script["strategy.weekly"] = GOOD
        self.ai(1)
        rid = next(r.id for r in self.org.desk.pending() if r.action.kind == "campaign")
        self.restart()
        self.decide(rid)
        self.assertEqual([g.source for g in self.work.goals.values()], [f"approval:{rid}"])
        self.assertTrue([f for f in self.org.facts.all() if f.kind == "strategy"])


class TestPermissions(Base):
    def test_a_volunteer_starts_nothing(self):
        for text in ("increase our visibility", "make a strategy to reach more schools", "find us sponsors",
                     "critique our pitch", "build a LinkedIn pipeline"):
            self.say(text, chat="300")
        self.assertEqual((self.work.items, self.work.goals, self.org.lane.queued()), ({}, {}, []))

    def test_a_volunteer_cannot_see_or_cancel_the_founders_work(self):
        self.say("make a strategy to reach more schools")
        self.assertIn("no W1", self.say("W1", chat="300"))
        self.assertIn("no W1", self.say("cancel W1", chat="300"))
        self.assertTrue(self.item().open)

    def test_meeting_items_are_offered_not_started(self):
        from app.departments.notes import BacklogItem
        b = BacklogItem("opportunities", "find grants for tool kits", "notes")
        self.org.backlog[b.id] = b
        self.assertEqual(self.org.offer_items("dhruva", [b]), 1)
        self.assertEqual(self.work.items, {})
        self.say(button=f"work_do:{b.id}")
        self.assertEqual((self.item().department, b.status), ("opportunities", "used"))
        self.assertIn("already handled", self.say(button=f"work_do:{b.id}"))


class TestOneDepartmentFailing(Base):
    def test_a_crash_in_one_department_is_a_failed_item_not_a_dead_board(self):
        self.org.critic.request = lambda about="": 1 / 0
        self.assertIn("didn't work", self.say("critique our pitch"))
        self.assertEqual(self.item().status, S.FAILED)
        self.say("find grants we can apply for")
        self.ai()
        self.assertEqual(self.item("W2").status, S.DONE)

    def test_no_worker_is_said_plainly(self):
        self.assertRegex(self.say("critique our pitch"), re.compile("waiting for Claude"))


if __name__ == "__main__":
    unittest.main()
