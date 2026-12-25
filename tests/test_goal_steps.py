"""Goals choose their own steps (ADR-0025): by rule from the goal's words, then by the strategist's plan."""
import unittest
from datetime import timedelta

from app.departments import plans
from app.departments.goal_steps import choose, parse_steps, settle, subject
from app.workflows.work import WorkStatus as S
from tests.test_work import PLAN, Base


def plan(*steps, text=PLAN):
    return text + "\nSTEPS:\n" + "\n".join(f"- {s}: it moves this goal" for s in steps)


class TestRules(unittest.TestCase):
    def test_different_goals_get_different_steps(self):
        for text, want in {
            "increase our visibility": {"post", "press", "partners", "email"},
            "raise money for tool kits": {"post", "sponsors", "grants"},
            "get companies to sponsor our school kits": {"post", "sponsors", "grants"},
            "grow our instagram followers": {"review", "week"},
            "improve our linkedin presence": {"review", "post"},
            "recruit volunteers from colleges": {"post", "partners", "email"},
            "get us noticed by newspapers": {"post", "press"},
            "run a campaign about saving water": {"post", "press"},
            "plan a campaign for grants": {"press", "grants"},
        }.items():
            with self.subTest(text):
                self.assertEqual(set(choose(text)[0]), want)

    def test_what_the_founder_rules_out_stays_out(self):
        self.assertEqual(choose("reach more schools, no press and no emails")[0], ["post", "partners"])
        self.assertEqual(choose("raise money without emailing anyone")[0], ["post", "grants"])
        self.assertTrue(choose("no posts, no press, no emails")[0])

    def test_a_step_that_can_only_fail_is_not_chosen(self):
        self.assertEqual(choose("grow our instagram followers", not_these={"week"})[0], ["review", "post"])

    def test_the_list_makes_sense_together(self):
        self.assertEqual(settle(["email"]), ["partners", "email"])
        self.assertEqual(settle(["email", "sponsors"], write_to="csr"), ["sponsors"])

    def test_a_post_without_a_plan_is_about_the_topic_not_the_goal(self):
        self.assertEqual(subject("run a campaign about saving water over the next month", "Org"), "saving water")
        self.assertEqual(subject("increase our visibility over the next month", "Org"), "what Org does")
        self.assertEqual(subject("recruit volunteers from colleges", "Org"), "volunteering with Org")


class TestPlanAnswer(unittest.TestCase):
    def test_steps_are_read_and_unknown_ones_ignored(self):
        got = parse_steps("- **grants**: pays for kits\n2. press - a story\n- schedule: three workshops\n- post")
        self.assertEqual(got, {"grants": "pays for kits", "press": "a story", "post": ""})

    def test_only_what_the_steps_use_is_required(self):
        short = "AUDIENCE: makers\nMESSAGE: build\nFIRST POST: none\nPRESS ANGLE: none\nWRITE TO: none\nASK: N/A"
        self.assertIsNone(plans.parse_plan(short))
        got = plans.parse_plan(short + "\nSTEPS:\n- grants: tools")
        self.assertEqual((got["press_angle"], got["write_to"], got["steps"]), ("", "", {"grants": "tools"}))
        self.assertNotIn("press", plans.plan_text(got))
        self.assertIsNone(plans.parse_plan(short + "\nSTEPS:\n- email: ask them"))


class TestGoals(Base):
    def by(self, gid="G1"):
        return {w.step: w for w in self.work.of_goal(gid)}

    def test_a_money_goal_asks_about_sponsors_at_once_without_any_ai(self):
        r = self.say("goal: raise money for tool kits")
        self.assertIn("money", r)
        by = self.by()
        self.assertEqual(set(by), {"plan", "post", "sponsors", "grants", "measure"})
        self.assertEqual((by["sponsors"].status, by["post"].status), (S.NEEDS_APPROVAL, S.WAITING))
        self.assertEqual({j.kind for j in self.org.lane.queued()}, {"strategy.plan", "opportunity.research"})

    def test_the_strategist_changes_the_steps_and_says_so_once(self):
        self.script["strategy.plan"] = plan("post", "grants")
        self.say("increase our visibility")
        self.assertIn("- grants:", next(iter(self.org.lane.jobs.values())).instructions)
        self.ai(1)
        by = self.by()
        self.assertEqual({k for k, w in by.items() if w.refs.get("left_out")}, {"press", "partners", "email"})
        self.assertEqual(by["grants"].status, S.WITH_AI)
        self.assertIn(by["grants"].id, by["measure"].after)
        self.assertEqual(self.sent_text().count("The strategist changed the steps"), 1)
        self.restart()                                                            # and it is all still so
        self.assertIn("Left out by the strategist", self.say("G1"))
        self.assertEqual(len(self.org.work_view("dhruva")["goals"][0]["items"]), 4)
        self.ai()
        self.assertNotIn("pr.angles", [j.kind for j in self.org.lane.jobs.values()])
        self.say(f"retry {self.by()['press'].id}")                                # the founder wants it after all
        self.assertEqual(self.by()["press"].status, S.WITH_AI)

    def test_a_plan_without_steps_keeps_the_choice(self):
        self.say("increase our visibility")
        self.ai(1)
        self.assertFalse([w for w in self.work.of_goal("G1") if w.refs.get("left_out")])
        self.assertNotIn("changed the steps", self.sent_text())

    def test_the_strategist_cannot_add_what_was_ruled_out_or_drop_what_was_asked(self):
        self.script["strategy.plan"] = plan("press", "post")
        self.say("goal: reach more schools, no press")
        self.assertIn("Added to G1", self.say("add grants to G1"))
        self.ai(1)
        by = self.by()
        self.assertNotIn("press", by)
        self.assertTrue(by["grants"].open)
        self.assertEqual(by["partners"].refs.get("left_out"), "yes")

    def test_an_email_the_founder_asked_for_keeps_its_research(self):
        self.script["strategy.plan"] = plan("post")
        self.say("run a campaign about saving water")
        self.say("add emails to G1")
        self.ai(1)
        by = self.by()
        self.assertEqual((by["partners"].status, by["press"].status), (S.WITH_AI, S.CANCELLED))
        self.assertIn(by["partners"].id, by["email"].after)

    def test_with_no_ai_the_steps_go_on_after_six_hours(self):
        self.say("run a campaign about saving water")
        real = self.work.clock
        self.work.clock = lambda: real() + timedelta(hours=5)
        self.work.advance()
        self.assertEqual(self.by()["post"].status, S.WAITING)
        self.work.clock = lambda: real() + timedelta(hours=7)
        self.work.advance()
        by = self.by()
        self.assertEqual((by["plan"].status, by["post"].status), (S.DONE, S.WITH_AI))
        self.assertTrue([j for j in self.org.lane.queued() if "saving water" in j.context and j.kind == "social.post"])
        self.assertNotIn("strategy.plan", [j.kind for j in self.org.lane.queued()])

    def test_skipping_the_plan_lets_every_step_work_from_the_goal(self):
        self.say("increase our visibility")
        self.say("skip W1")
        self.ai()
        by = self.by()
        self.assertEqual({k: by[k].status for k in ("post", "press", "partners", "email")}, {
            "post": S.NEEDS_APPROVAL, "press": S.DONE, "partners": S.DONE, "email": S.NEEDS_APPROVAL})

    def test_adding_to_a_goal(self):
        self.say("run a campaign about saving water")
        self.assertIn("already has that", self.say("add press to G1"))
        self.assertIn("I can add", self.say("add fireworks to G1"))
        self.assertIn("no G9", self.say("add grants to G9"))
        self.assertIn("Only the founder", self.say("add grants to G1", chat="300"))
        self.assertIn("Only the founder", self.say("goal: raise money", chat="300"))
        self.assertEqual(len(self.work.goals), 1)

    def test_undo_takes_back_the_added_step_then_the_goal(self):
        self.say("goal: grow our instagram followers")
        self.say("add grants to G1")
        added = next(w for w in self.work.of_goal("G1") if w.step == "grants")
        self.say("undo")
        self.assertTrue(added.skipped)
        self.assertEqual(self.work.goals["G1"].status, "active")
        self.say("undo")
        self.say("yes")
        self.assertEqual(self.work.goals["G1"].status, "stopped")

    def test_the_founders_programmes_are_not_a_goal(self):
        self.say("goal: plan the workshop for January")
        self.say("goal: run three workshops next month")
        self.assertEqual(self.work.goals, {})


if __name__ == "__main__":
    unittest.main()
