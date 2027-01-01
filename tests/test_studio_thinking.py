"""Every post starts from an idea: the thinking step, what it picks, and what happens when nobody could think."""
import json
import unittest
from datetime import date

from app.studio import thinking
from app.studio.service import parse_plan, parse_words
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


class InTheStudio(Base):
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

    def test_the_idea_picks_the_design_and_the_person_is_told_it(self):
        d = self.make(reply())
        self.assertEqual((d["status"], d["headline"], self.spec()["layout"]), ("ready", WORDS["headline"], "pass"))
        self.assertIn("THINK FIRST", self.asked[0][0])
        told = next(c for c in d["checks"] if c["about"] == "idea")
        self.assertIn(PLAN["chosen"], told["says"])
        self.assertIn("an empty stool", told["says"])

    def test_words_without_thinking_are_sent_back_once(self):
        d = self.make(json.dumps(WORDS), reply())
        self.assertEqual((len(self.asked), d["plan"]["chosen"]), (2, PLAN["chosen"]))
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


class Reading(unittest.TestCase):
    def test_one_reply_holds_both(self):
        self.assertEqual(parse_words(reply())["headline"], WORDS["headline"])
        self.assertEqual(parse_plan(reply())["kind"], "invite")
        self.assertIsNone(parse_plan(json.dumps(WORDS)))


if __name__ == "__main__":
    unittest.main()
