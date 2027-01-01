"""Every post starts from an idea: the thinking step, what it picks, and what happens when nobody could think."""
import json
import unittest
from datetime import date, datetime, timedelta

from app.channels.model import InboundMessage
from app.studio import thinking
from app.studio.service import parse_plan, parse_words
from app.workflows.approvals import ApprovalStatus
from tests.test_studio import Base

PLAN = {"kind": "invite", "reading": "get newcomers through the door", "ideas": ["a pass made out to you",
        "an empty stool", "a half-built thing"], "chosen": "You are already on the list.", "why": "it feels personal",
        "framework": "pass"}
WORDS = {"headline": "Your name is on the list", "second": "", "detail": "", "caption": "We saved you a place."}


def reply(plan=PLAN, **words) -> str:
    return json.dumps({"plan": plan, **WORDS, **words})


class Checking(unittest.TestCase):
    def test_thinking_that_was_not_done_is_not_a_plan(self):
        self.assertEqual(thinking.check(PLAN)["framework"], "pass")
        for bad in (None, "x", {}, {**PLAN, "ideas": ["a stool", "A stool!", " a  stool"]}, {**PLAN, "ideas": "one"},
                    {**PLAN, "chosen": ""}, {**PLAN, "why": " "}, {**PLAN, "framework": "vibes"},
                    {**PLAN, "framework": "before-turn-after"},
                    {**PLAN, "framework": "before-turn-after", "before": "a very long old thing", "after": "x"}):
            self.assertIsNone(thinking.check(bad), bad)

    def test_the_plan_comes_out_of_a_chat_post_and_the_rest_stays(self):
        plan, rest = thinking.take_out("PLAN:\n" + json.dumps(PLAN, indent=1) + "\nPOST:\nhello\nCOVER:\nHi")
        self.assertEqual((plan["chosen"], rest.strip()), (PLAN["chosen"], "POST:\nhello\nCOVER:\nHi"))
        self.assertEqual(thinking.take_out("PLAN:\n{broken\nPOST:\nhello"), (None, "POST:\nhello"))
        self.assertEqual(thinking.take_out("POST:\nhello"), (None, "POST:\nhello"))

    def test_by_rules_the_type_of_post_picks_the_structure_and_claims_no_idea(self):
        for brief, kind, framework in (("Invite schools to our open day", "invite", "pass"),
                                       ("Thank our sponsors", "thank you", "message"),
                                       ("We need volunteers on Sunday", "call to join", "notice"),
                                       ("Happy New Year, we are back", "greeting", "message"),
                                       ("The bench", "story", "message")):
            got = thinking.guess(brief, 0)
            self.assertEqual((got["kind"], got["framework"], got["chosen"]), (kind, framework, ""), brief)
        self.assertEqual(thinking.guess("recap of yesterday", 3)["framework"], "proof")

    def test_a_design_needs_its_photographs_and_a_words_only_one_never_hides_them(self):
        known = ["torn", "letter", "tag", "table", "pass"]
        pick = lambda f, n, avoid=(): thinking.design({"framework": f}, n, known, list(avoid))      # noqa: E731
        self.assertEqual([pick("pass", 0), pick("pass", 2), pick("gathering", 2), pick("gathering", 3)],
                         ["pass", "", "", "table"])
        self.assertEqual([pick("message", 0), pick("message", 0, ["letter"]), pick("message", 0, known)],
                         ["letter", "tag", "letter"])


class Desk(Base):
    def setUp(self):
        super().setUp()
        self.asked = []
        for f in ("turn.py", "admit.py"):
            (self.dir / "social-pipeline/engine/tools" / f).write_text("")

    def make(self, *replies, **kw):
        left = list(replies)

        def ask(system, user):
            self.asked.append((system, user))
            return (left.pop(0), "a free model") if left else None
        self.s.studio.ask = ask
        d = self.s.studio.create(self.org.founders()[0], **{"brief": "Invite schools to our workshop", **kw})
        self.s.studio.drain()
        return self.s.studio.draft(d["id"])

    def spec(self):
        return json.loads((self.dir / "social-pipeline/engine/tools/seen.json").read_text())["spec"]


class InTheStudio(Desk):
    def test_the_idea_picks_the_design_and_the_person_is_told_it(self):
        d = self.make(reply())
        self.assertEqual((d["status"], d["headline"], self.spec()["layout"]), ("ready", WORDS["headline"], "pass"))
        self.assertIn("THINK FIRST", self.asked[0][0])
        told = next(c for c in d["checks"] if c["about"] == "idea")
        self.assertIn(PLAN["chosen"], told["says"])
        self.assertIn("an empty stool", told["says"])

    def test_words_without_thinking_are_sent_back_once(self):
        d = self.make(json.dumps(WORDS), reply())
        self.assertEqual(d["plan"]["chosen"], PLAN["chosen"])
        self.assertIn("had no finished plan", self.asked[1][1])
        d = self.make(json.dumps(WORDS), json.dumps(WORDS))
        self.assertTrue(d["plan"]["by_rules"])
        self.assertEqual(d["headline"], WORDS["headline"])

    def test_with_no_model_it_says_there_was_no_idea(self):
        d = self.make()
        self.assertEqual(self.spec()["layout"], "pass")
        self.assertIn("No idea was thought up", next(c for c in d["checks"] if c["about"] == "idea")["says"])

    def test_the_old_and_new_reach_the_board_but_invented_numbers_do_not(self):
        y = date.today().year
        turn = {**PLAN, "framework": "before-turn-after", "before": str(y - 1), "after": str(y)}
        self.make(reply(turn))
        self.assertEqual([self.spec().get(k) for k in ("layout", "before", "after")], ["turn", str(y - 1), str(y)])
        d = self.make(reply({**turn, "before": "300", "after": "900"}))
        self.assertTrue(d["plan"]["by_rules"])
        self.assertNotIn("before", self.spec())

    def test_a_person_s_design_and_words_win(self):
        d = self.make(reply(), headline="Come on Sunday", caption="Ours.", layout="torn")
        self.assertEqual((d["headline"], d["caption"], self.spec()["layout"]), ("Come on Sunday", "Ours.", "torn"))
        self.assertEqual(d["plan"]["chosen"], PLAN["chosen"])

    def test_claude_s_better_idea_draws_it_again(self):
        d = self.make(reply())
        self.assertTrue(self.s.studio.better_words(d["id"], reply({**PLAN, "framework": "notice"}), "Claude"))
        self.s.studio.drain()
        self.assertEqual(self.spec()["layout"], "notice")
        self.assertEqual(self.s.studio.draft(d["id"])["plan"]["framework"], "notice")

    def test_an_idea_needing_its_own_picture_says_so(self):
        d = self.make(reply({**PLAN, "framework": "symbol"}))
        self.assertTrue(any("AI designer" in c["says"] for c in d["checks"]))

    def test_a_chat_post_brings_its_plan(self):
        d = self.make(headline="H", caption="C", written_by="Claude", post_request="r1", plan=thinking.check(PLAN))
        self.assertEqual((self.asked, self.spec()["layout"]), ([], "pass"))
        self.assertEqual(d["headline"], "H")


def found(*problems, reads_as="a list", verdict="fix") -> str:
    return json.dumps({"reads_as": reads_as, "problems": list(problems), "verdict": verdict})


class Critique(Desk):
    BETTER = {**PLAN, "chosen": "A pass with the day on it."}

    def critique(self, d):
        return next(c for c in d["checks"] if c["about"] == "critique")

    def test_what_the_critic_finds_is_fixed_before_it_is_drawn(self):
        d = self.make(reply(), found("Who is you?"), reply(self.BETTER, headline="Come and build"), found())
        self.assertEqual((d["plan"]["chosen"], d["headline"]), (self.BETTER["chosen"], "Come and build"))
        self.assertTrue(thinking.passed(d["plan"]))
        self.assertIn("Attacked 2 times", self.critique(d)["says"])
        critic, writer = self.asked[1], self.asked[2]
        self.assertIn(WORDS["headline"], critic[1])
        self.assertNotIn(PLAN["why"], critic[1])                     # the critic never hears the reasons
        self.assertIn("Who is you?", writer[1])

    def test_one_quiet_critic_is_not_enough(self):
        d = self.make(reply(), found(), found())
        self.assertEqual(len(d["plan"]["rounds"]), 2)
        self.assertIn("Look harder", self.asked[2][1])
        self.assertEqual(self.critique(d)["level"], "ok")

    def test_it_stops_after_three_and_says_what_is_still_wrong(self):
        d = self.make(reply(), found("a"), reply(), found("b"), reply(),
                      found("Present in what?", verdict="drop"), reply())
        self.assertEqual((len(d["plan"]["rounds"]), len(self.asked)), (3, 6))
        self.assertEqual((self.critique(d)["level"], "Present in what?" in self.critique(d)["says"]), ("look", True))

    def test_a_fix_with_an_invented_number_is_not_taken(self):
        d = self.make(reply(), found("dull"), reply(self.BETTER, headline="4000 people came"))
        self.assertEqual((d["headline"], d["plan"]["chosen"]), (WORDS["headline"], PLAN["chosen"]))
        self.assertEqual(self.critique(d)["level"], "look")

    def test_a_person_s_words_survive_the_fix(self):
        d = self.make(reply(), found("x"), reply(headline="Other"), found(), headline="Mine")
        self.assertEqual(d["headline"], "Mine")
        self.assertIn("HEADLINE: Mine", self.asked[1][1])

    def test_a_chat_post_by_a_free_model_is_attacked_too(self):
        d = self.make(found("x"), reply(self.BETTER, caption="Better."), found(), headline="H", caption="C",
                      written_by="a free model", post_request="r1", plan=thinking.check(PLAN))
        self.assertEqual((d["caption"], d["claims"]), ("Better.", {}))

    def test_no_critic_free_is_said(self):
        self.assertIn("too little critique", self.critique(self.make(reply()))["says"])

    def test_rounds_in_one_reply_count_for_a_writer_on_its_own(self):
        rounds = [json.loads(found("x")), json.loads(found())]
        self.assertTrue(thinking.passed(thinking.check({**PLAN, "rounds": rounds})))
        self.assertFalse(thinking.passed(thinking.check({**PLAN, "rounds": rounds[:1]})))
        self.assertIn("attack the idea", thinking.ALONE)


NEW_YEAR = {**PLAN, "messages": [{"say": "Happy New Year", "size": "main"}, {"say": "We are back", "size": "small"}]}


class FollowUps(Desk):
    def first(self, plan=NEW_YEAR):
        d = self.make(reply(plan))
        self.s.studio.ask = lambda s, u: None
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        return d, rid

    def approve(self, rid):
        self.org.desk.handle_button("dhruva", f"approve:{rid}")
        self.org.deliver()

    def waiting(self):
        return [f for f in self.org.follow_ups.values() if f["status"] == "waiting"]

    def say(self, text="", button=None):
        return self.org.dispatcher.handle(InboundMessage("telegram", "100", text=text, button_reply=button))

    def test_a_small_message_asks_for_its_own_post_even_if_the_plan_forgot(self):
        self.assertEqual(thinking.check(NEW_YEAR)["follow_up"]["message"], "We are back")
        self.assertIsNone(thinking.check(PLAN)["follow_up"])
        kept = thinking.check({**NEW_YEAR, "follow_up": {"message": "Back!", "in_days": 30, "why": "x"}})["follow_up"]
        self.assertEqual((kept["message"], kept["in_days"]), ("Back!", 3))

    def test_remembered_on_approval_drafted_a_day_ahead_and_never_posted_alone(self):
        d, rid = self.first()
        self.assertIn("follow-up", next(c for c in d["checks"] if c["about"] == "follow-up")["says"])
        self.assertEqual(self.waiting(), [])
        self.approve(rid)
        f, = self.waiting()
        self.assertTrue(any("needs a follow-up post" in str(m) for m in self.tg.sent))
        at = datetime.fromisoformat(f["at"])
        self.assertEqual(self.org.send_follow_ups(at - timedelta(hours=30)), 0)
        self.assertEqual(self.org.send_follow_ups(at - timedelta(hours=20)), 1)
        self.assertEqual(self.org.send_follow_ups(at - timedelta(hours=20)), 0)
        self.s.studio.drain()
        self.state.worker.submit(lambda: None).result(timeout=20)           # what the studio handed back has been done
        r, = [r for r in self.org.desk.pending() if r.action.kind == "post"]
        self.assertEqual(datetime.fromisoformat(self.org.planner.schedule[r.id]), at)
        self.assertNotIn(r.id, self.org.publisher.published)
        self.approve(r.id)                                        # a follow-up never asks for another
        self.assertEqual(len(self.org.follow_ups), 1)

    def test_it_can_be_dropped_and_brought_back(self):
        self.approve(self.first()[1])
        f, = self.waiting()
        self.assertIn("We are back", str(self.say("follow-ups")))
        self.say(button=f"fdrop:{f['id']}")
        self.assertEqual(self.waiting(), [])
        self.say("undo")
        self.assertEqual(len(self.waiting()), 1)
        self.say("drop the follow-up post")
        self.assertEqual(self.waiting(), [])

    def test_no_follow_up_once_the_first_post_is_taken_back(self):
        d, rid = self.first()
        self.approve(rid)
        self.org.desk.requests[rid].status = ApprovalStatus.REJECTED
        f, = self.waiting()
        self.assertEqual(self.org.send_follow_ups(datetime.fromisoformat(f["at"])), 0)
        self.assertEqual(self.waiting(), [])

    def test_after_the_computer_was_off_it_moves_to_a_day_it_can_make(self):
        self.approve(self.first()[1])
        f, = self.waiting()
        late = datetime.fromisoformat(f["at"]) + timedelta(days=3)
        self.org.send_follow_ups(late)
        self.assertGreater(datetime.fromisoformat(f["at"]) - late, timedelta(hours=8))

    def test_an_invented_number_never_becomes_the_next_brief(self):
        d = self.make(reply({**NEW_YEAR, "follow_up": {"message": "4000 came", "in_days": 1, "why": "x"}}))
        self.assertIsNone(d["plan"]["follow_up"])


class Reading(unittest.TestCase):
    def test_one_reply_holds_both(self):
        self.assertEqual(parse_words(reply())["headline"], WORDS["headline"])
        self.assertEqual(parse_plan(reply())["kind"], "invite")
        self.assertIsNone(parse_plan(json.dumps(WORDS)))


if __name__ == "__main__":
    unittest.main()
