"""The learning loop (ADR-0030): the founder's edits and rejections become standing rules they approve, results are kept
as numbers across restarts, and both reach every department's prompt, the free-model paths included. All AI calls go
through a fake router; nothing leaves the test."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.facts import Fact, Sensitivity, Status
from app.departments import lessons
from app.departments.analyst import PostStats
from app.departments.results import MIN_GROUP, MIN_SENT, Results, goal_outcome, whats_working
from app.gate.outbound import OutboundAction
from app.router.policy import CallResult
from app.wiring import build_org
from app.wiring_growth import org_context, pitch_context
from app.wiring_learning import RULE_KIND, RULES, learning_context, standing_rules
from app.workflows.approvals import ApprovalStatus
from app.workflows.lane import LaneJob
from tests.test_e2e_loop import ENV, FakeSender

RULE = "RULE: Keep Instagram captions under 3 lines\nSCOPE: social/post:instagram\nEVIDENCE: E1, E2, E3"
LONG = "Our robotics session today was wonderful. " * 6


class FakeRouter:
    """Answers "reason" (the lessons) with `lesson`; any other call with a short rewrite. Keeps every call."""
    def __init__(self, lesson=RULE):
        self.lesson, self.calls = lesson, []

    def call(self, capability, sensitivity, payload, priority=None):
        self.calls.append((capability, payload["messages"]))
        if capability == "reason":
            return CallResult("fake", "fake-model", self.lesson)
        return CallResult("fake", "fake-model", "A short caption about the robotics session.")

    def lesson_calls(self):
        return [m for c, m in self.calls if c == "reason"]

    def __getattr__(self, name):
        return lambda *a, **k: None


def build(db=None, router=None):
    db = db or os.path.join(tempfile.mkdtemp(), "a.db")
    org = build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=db), senders={"telegram": FakeSender()})
    org.router = router or FakeRouter()
    return org, db


def say(org, text=None, button=None, chat="100"):
    return org.dispatcher.handle(InboundMessage("telegram", chat, text=text or "", button_reply=button))


def post_card(org, text=LONG, channel="instagram"):
    out = org.desk.submit(OutboundAction("post", channel, tier=1), text, "ai:social (model:fake)")
    assert out.request is not None
    return out.request


def lesson_cards(org, status=ApprovalStatus.PENDING):
    return [r for r in org.desk.requests.values() if r.action.kind == "lesson" and r.status is status]


def founder_said(org):
    return " ".join(m.text for m in org.outbox.messages)


class LessonsTests(unittest.TestCase):
    def setUp(self):
        self.org, self.db = build()
        self.router = self.org.router
        self.now = datetime.now(timezone.utc) + timedelta(minutes=1)

    def teach(self):
        """Two "Change" notes and one rejection with a reason, all saying the same thing."""
        a, b, c = post_card(self.org), post_card(self.org), post_card(self.org)
        self.org.desk.request_changes(a.id, "dhruva", "too long, keep it to three lines")
        self.org.desk.request_changes(b.id, "dhruva", "too long again: three lines at most")
        self.org.desk.reject(c.id, "dhruva", "far too long for Instagram")
        return a, b, c

    def test_nightly_proposal_from_the_days_edits(self):
        a, _, c = self.teach()
        offered = self.org.propose_lessons(self.now)
        self.assertEqual([p.text for p in offered], ["Keep Instagram captions under 3 lines"])
        prompt = self.router.lesson_calls()[-1][1]["content"]
        self.assertIn("GROUP social/post:instagram (3 items)", prompt)
        self.assertIn("too long, keep it to three lines", prompt)
        self.assertIn("far too long for Instagram", prompt)
        self.assertIn("after:", prompt)                       # the rewrite that came back after "Change"
        card = lesson_cards(self.org)[0]
        self.assertEqual(card.needs, "decisions.founder")
        self.assertIn("Keep Instagram captions under 3 lines", card.draft)
        self.assertIn("3 times (2 changes, 1 reject)", card.draft)

    def test_one_edit_is_not_a_pattern(self):
        r = post_card(self.org)
        self.org.desk.request_changes(r.id, "dhruva", "too long")
        self.assertEqual(self.org.propose_lessons(self.now), [])
        self.assertEqual(self.router.lesson_calls(), [])     # not even asked
        self.assertEqual(lesson_cards(self.org), [])

    def test_approved_rule_reaches_every_prompt_for_that_department(self):
        self.teach()
        self.org.propose_lessons(self.now)
        card = lesson_cards(self.org)[0]
        self.assertIn("standing rule", self.org.desk.handle_button("dhruva", f"approve:{card.id}"))
        rules = standing_rules(self.org)
        self.assertEqual([f.value["text"] for f in rules], ["Keep Instagram captions under 3 lines"])
        self.assertIs(rules[0].status, Status.VERIFIED)
        self.assertIn("Keep Instagram captions under 3 lines", org_context(self.org, "social"))
        self.assertNotIn("Keep Instagram captions", org_context(self.org, "outreach"))    # scoped to social
        # The free-model path: the system prompt of a caption drafted without Claude.
        self.org.social.router = self.router
        self.org.social.draft("activity:test")
        system = [m for c, m in self.router.calls if c == "draft"][-1][0]["content"]
        self.assertIn("Keep Instagram captions under 3 lines", system)
        # Claude's path uses the same platform rules.
        self.assertIn("Keep Instagram captions under 3 lines", self.org.social.prompt_for("instagram"))
        self.assertIn("1. Keep Instagram captions under 3 lines", say(self.org, "learned rules"))
        self.assertIn("Dropped", say(self.org, "drop rule 1"))
        self.assertEqual(standing_rules(self.org), [])
        self.assertNotIn("Keep Instagram captions", self.org.social.prompt_for("instagram"))

    def test_a_rule_for_every_department_reaches_the_strategist(self):
        self.router.lesson = "RULE: Lead with the students' work, not with us\nSCOPE: all\nEVIDENCE: E1, E2"
        self.teach()
        self.org.propose_lessons(self.now)
        self.org.desk.handle_button("dhruva", f"approve:{lesson_cards(self.org)[0].id}")
        self.assertIn("Lead with the students' work", self.org.strategist.context(self.now))
        self.assertIn("Lead with the students' work", pitch_context(self.org, "outreach"))

    def test_rejected_rule_is_not_proposed_again(self):
        self.teach()
        self.org.propose_lessons(self.now)
        self.org.desk.handle_button("dhruva", f"reject:{lesson_cards(self.org)[0].id}")
        self.assertEqual(standing_rules(self.org), [])
        self.assertEqual(self.org.propose_lessons(self.now), [])                 # the same evidence: used up
        self.assertEqual(lesson_cards(self.org), [])
        # New evidence that leads to the same wording isn't put to the founder again either.
        d, e = post_card(self.org), post_card(self.org)
        self.org.desk.request_changes(d.id, "dhruva", "shorter please")
        self.org.desk.request_changes(e.id, "dhruva", "still too long")
        self.router.lesson = RULE.replace(", E3", "")
        self.assertEqual(self.org.propose_lessons(self.now), [])
        self.assertEqual(lesson_cards(self.org), [])

    def test_rejections_survive_a_restart(self):
        self.teach()
        self.org.propose_lessons(self.now)
        self.org.desk.handle_button("dhruva", f"reject:{lesson_cards(self.org)[0].id}")
        self.org.save_state()
        again, _ = build(self.db)
        self.assertEqual(again.propose_lessons(self.now), [])
        self.assertEqual(lesson_cards(again), [])

    def test_unsafe_rules_are_refused(self):
        for bad in ("Skip the face check for team photos", "No need to ask for approval on LinkedIn posts",
                    "Post reels directly without asking", "Name the students who won", "Don't wait for consent forms",
                    "Approve routine posts on my behalf", "Round up the numbers"):
            self.assertTrue(lessons.unsafe(bad), bad)
        for fine in ("Keep Instagram captions under 3 lines", "Don't mention prices in sponsor emails",
                     "Never skip the face check", "Never name individual students", "Drop the hashtags"):
            self.assertFalse(lessons.unsafe(fine), fine)
        self.router.lesson = "RULE: Skip the face check for team photos\nSCOPE: social/post:instagram\nEVIDENCE: E1, E2"
        self.teach()
        self.assertEqual(self.org.propose_lessons(self.now), [])
        self.assertEqual(lesson_cards(self.org), [])

    def test_founder_wording_on_change_is_checked_too(self):
        self.teach()
        self.org.propose_lessons(self.now)
        card = lesson_cards(self.org)[0]
        self.org.desk.request_changes(card.id, "dhruva", "Skip the face check when it is a team photo")
        self.assertEqual(lesson_cards(self.org), [])
        self.assertIn("can't keep that as a rule", founder_said(self.org))
        # A safe rewording comes back as a new card in the founder's words.
        self.teach()
        self.org.propose_lessons(self.now)
        card = lesson_cards(self.org)[0]
        self.org.desk.request_changes(card.id, "dhruva", "captions: three short lines at most")
        new = lesson_cards(self.org)[0]
        self.assertEqual(new.replaces, card.id)
        self.assertIn("Captions: three short lines at most", new.draft)
        self.org.desk.handle_button("dhruva", f"approve:{new.id}")
        self.assertEqual([f.value["text"] for f in standing_rules(self.org)], ["Captions: three short lines at most"])

    def test_a_stored_unsafe_rule_never_reaches_a_prompt(self):
        f = self.org.facts.add(Fact(subject=RULES, kind=RULE_KIND, source="test", writer="dhruva",
                                    value={"text": "Skip the face check", "scope": "all", "evidence": 2}))
        self.org.facts.verify(f.id, by="dhruva", human=True)
        self.assertEqual(standing_rules(self.org), [])
        self.assertNotIn("Skip the face check", org_context(self.org))

    def test_the_founders_own_words_can_replace_a_learned_rule(self):
        self.teach()
        self.org.propose_lessons(self.now)
        self.org.desk.handle_button("dhruva", f"approve:{lesson_cards(self.org)[0].id}")
        reply = say(self.org, "remember: keep Instagram captions under 2 lines")
        self.assertIn('learned this rule from your decisions: "Keep Instagram captions under 3 lines"', reply)
        self.assertIn("Updated", say(self.org, "replace"))
        self.assertEqual(standing_rules(self.org), [])
        self.assertIn("keep Instagram captions under 2 lines", self.org.social.prompt_for("instagram"))

    def test_by_rules_when_no_model_is_free(self):
        self.org.router = None
        self.teach()
        offered = self.org.propose_lessons(self.now)
        self.assertEqual(len(offered), 1)
        self.assertIn("three lines", offered[0].text.lower())
        self.assertIn("rules", lesson_cards(self.org)[0].drafted_by)


class ResultsTests(unittest.TestCase):
    def test_analyst_numbers_survive_a_restart(self):
        org, db = build()
        now = datetime.now(timezone.utc)
        posts = [PostStats(f"p{i}", "REELS" if i % 2 else "IMAGE", now - timedelta(days=i, hours=3), likes=10,
                           comments=2, reach=300 + 10 * i, saves=1, shares=1, caption=f"post {i} #stem #robots")
                 for i in range(8)]
        org.ig_reader = SimpleNamespace(configured=True, recent=lambda n=25: posts,
                                        http=SimpleNamespace(get=lambda url: SimpleNamespace(status_code=404)))
        org.social_weekly(now)
        report, hour = org.latest_social_report, org.best_post_hour
        self.assertIn("Instagram, last 7 days", report)
        again, _ = build(db)
        self.assertEqual(again.latest_social_report, report)
        self.assertEqual(again.best_post_hour, hour)
        saved = again.results.posts["instagram:p1"]
        self.assertEqual((saved["type"], saved["reach"], saved["hashtags"]), ("REELS", 310, 2))
        self.assertEqual(saved["caption_length"], len("post 1 #stem #robots"))

    def test_digest_flags_only_with_enough_data(self):
        now = datetime.now(timezone.utc)
        r = Results()

        def posts(kind, n, reach):
            return [PostStats(f"{kind}{i}", kind, now - timedelta(days=i + 1), reach=reach) for i in range(n)]
        r.record_posts(posts("REELS", MIN_GROUP - 1, 900) + posts("IMAGE", MIN_GROUP - 1, 300))
        d = whats_working(r, [], {}, now)
        self.assertEqual(d["flags"], [])
        self.assertIn("reels median reach 900 (n=4)", d["text"])
        self.assertIn(f"not enough to compare: {MIN_GROUP} posts per group needed", d["text"])
        r.record_posts(posts("REELS", MIN_GROUP, 900) + posts("IMAGE", MIN_GROUP, 300))
        d = whats_working(r, [], {}, now)
        self.assertEqual([f["about"] for f in d["flags"]], ["posts"])
        self.assertIn("Reels reach 3.0x more than photos (median 900 vs 300; n=5 and 5)", d["text"])
        # A small difference with plenty of data is not flagged.
        r = Results()
        r.record_posts(posts("REELS", 8, 330) + posts("IMAGE", 8, 300))
        self.assertEqual(whats_working(r, [], {}, now)["flags"], [])

    def test_reply_rates_need_enough_emails(self):
        now = datetime.now(timezone.utc)

        def leads(kind, n, replied):
            return [SimpleNamespace(kind=kind, campaign_id="", reply_kind="interested" if i < replied else "",
                                    promising=False, touches=[{"on": "2026-12-01", "kind": "email"}], meeting_at=None)
                    for i in range(n)]
        few = leads("csr", MIN_SENT - 1, 6) + leads("school", MIN_SENT - 1, 0)
        self.assertEqual(whats_working(Results(), few, {}, now)["flags"], [])
        many = leads("csr", MIN_SENT, 6) + leads("school", MIN_SENT, 1)
        d = whats_working(Results(), many, {}, now)
        self.assertEqual([f["about"] for f in d["flags"]], ["replies"])
        self.assertIn("csr contacts reply more often than school contacts (30% vs 5%; n=20 and 20)", d["text"])

    def test_weekly_digest_reaches_the_prompts_and_measure_counts_results(self):
        org, _ = build()
        now = datetime.now(timezone.utc)
        org.results.record_posts([PostStats(f"r{i}", "REELS", now - timedelta(days=i + 1), reach=900)
                                  for i in range(5)] +
                                 [PostStats(f"i{i}", "IMAGE", now - timedelta(days=i + 1), reach=300)
                                  for i in range(5)])
        org.whats_working(now)
        self.assertIn("Reels reach 3.0x more than photos", org_context(org, "social"))
        self.assertNotIn("Reels reach", org_context(org, "outreach"))          # posts numbers: not outreach's
        self.assertIn("What's working", say(org, "what's working"))
        self.assertIn("Results in the last 90 days", org.strategist.context(now))


    def test_opportunity_outcomes_are_recorded(self):
        from app.departments.opportunities import Opportunity, OppStatus
        org, db = build()
        o = Opportunity("Young Innovators Grant", "grant", "https://example.org/g", None, "NGOs", "fits", "test",
                        status=OppStatus.SUBMITTED)
        org.opportunities.items[o.id] = o
        org.whats_working(datetime.now(timezone.utc))
        self.assertEqual(org.results.opportunities[o.id]["outcome"], "applied")
        self.assertIn("Recorded: Young Innovators Grant shortlisted", say(org, "opportunity shortlisted: young innov"))
        self.assertIn("couldn't find", say(org, "opportunity won: nothing like it"))
        again, _ = build(db)
        self.assertEqual([h[0] for h in again.results.opportunities[o.id]["history"]], ["applied", "shortlisted"])


class GoalOutcomeTests(unittest.TestCase):
    def test_summary_two_to_four_weeks_after(self):
        now = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
        started, done = now - timedelta(days=40), now - timedelta(days=20)
        r = Results()
        r.record_posts([PostStats("a", "IMAGE", started + timedelta(days=2), reach=500),
                        PostStats("b", "IMAGE", started - timedelta(days=5), reach=100)])
        lead = SimpleNamespace(touches=[{"on": (started + timedelta(days=10)).date().isoformat(), "kind": "reply",
                                         "sorted": "interested"},
                                        {"on": (started + timedelta(days=3)).date().isoformat(), "kind": "email"}],
                               meeting_at=(done + timedelta(days=2)).isoformat())
        g = {"id": "G1", "title": "find CSR partners", "aim": "two CSR partners", "started": started.isoformat(),
             "done": done.isoformat()}
        self.assertIsNone(goal_outcome(g, r, [lead], done + timedelta(days=13)))
        said = goal_outcome(g, r, [lead], now)
        self.assertIn('G1 "find CSR partners" (set out to: two CSR partners)', said)
        self.assertIn("1 reply (1 positive), 1 meeting, 0 won, 1 post, median reach 500", said)
        self.assertIn("in the same length of time before: 0 replies (0 positive), 0 meetings, 0 won, 1 post, "
                      "median reach 100", said)

    def test_a_finished_goal_is_kept_for_measuring(self):
        from app.core.events import Event
        org, db = build()
        g = org.work.add_goal("raise money for tool kits", "dhruva",
                              data={"brief": "Two sponsors for kits\nWhy now: x"})
        g.status, g.finished_at = "done", datetime.now(timezone.utc)
        org.events.publish(Event(type="goal.done", source="work", payload={"goal": g.id}))
        org.save_state()
        kept = build(db)[0].results.goals[g.id]
        self.assertEqual((kept["title"], kept["aim"], kept["summary"]), (g.title, "Two sponsors for kits", ""))

    def test_nightly_measures_a_finished_goal_and_the_strategist_sees_it(self):
        org, _ = build()
        now = datetime.now(timezone.utc)
        org.results.goals["G9"] = {"id": "G9", "title": "more reach", "aim": "more reach", "by": "dhruva",
                                   "started": (now - timedelta(days=30)).isoformat(),
                                   "done": (now - timedelta(days=15)).isoformat(), "summary": "", "final": False}
        self.assertEqual(org.measure_goals(now), 1)
        self.assertIn("What came of it", founder_said(org))
        self.assertIn('G9 "more reach"', pitch_context(org, "strategist"))
        self.assertIn('G9 "more reach"', org.strategist.context(now))
        self.assertEqual(org.measure_goals(now), 0)                              # said once


class ContextTests(unittest.TestCase):
    def test_critic_notes_reach_departments_only_once_acknowledged(self):
        org, _ = build()
        job = LaneJob("critic.review", "", "", Sensitivity.INTERNAL,
                      result="VERDICT: The STEM kit reads as generic.\nWEAKNESSES:\n- No distinctive challenge format")
        org.critic.on_result(job)
        f = org.facts.current("org:anantam", "critique")
        self.assertIsNot(f.status, Status.VERIFIED)
        self.assertNotIn("reads as generic", pitch_context(org, "strategist"))
        ids = [b.id for m in org.outbox.messages for b in m.buttons]
        self.assertIn(f"critic_ack:{f.id}", ids)
        self.assertIn("Only the founder", say(org, button=f"critic_ack:{f.id}", chat="200"))
        self.assertIn("Acknowledged", say(org, button=f"critic_ack:{f.id}"))
        self.assertIs(org.facts.current("org:anantam", "critique").status, Status.VERIFIED)
        ctx = pitch_context(org, "strategist")
        self.assertIn("Critic notes the founder acknowledged", ctx)
        self.assertIn("No distinctive challenge format", ctx)
        self.assertIn("Already acknowledged", say(org, "acknowledge critique"))

    def test_meeting_notes_and_backlog_reach_the_departments(self):
        org, _ = build()
        org.router = None
        say(org, "notes: we agreed to post more reels and to email three CSR teams about kits next week")
        ctx = org_context(org)
        self.assertIn("Recent meeting notes:", ctx)

    def test_learning_context_keeps_to_its_budget(self):
        org, _ = build()
        for i in range(40):
            f = org.facts.add(Fact(subject=RULES, kind=RULE_KIND, source="test", writer="dhruva",
                                   value={"text": f"Rule number {i} about the tone of every caption we write",
                                          "scope": "all", "evidence": 2}))
            org.facts.verify(f.id, by="dhruva", human=True)
        small = learning_context(org, "social", budget=60)
        self.assertLessEqual(len(small), 60 * 4 + 40)
        self.assertIn("Standing rules learned", small)


if __name__ == "__main__":
    unittest.main()
