"""Conversation is the default and rules are the shortcuts (ADR-0026).

Unclear messages get a real reply, asks for a view get a discussion and a recommendation, only clearly offered ideas
are filed, workflows start only on clear wording, and without any AI the commands still work."""
import unittest

from app.gate.outbound import OutboundAction
from app.pa.brain import DISCUSS_PROMPT
from app.pa.conversation import (
    CALL_TOKENS,
    KEEP,
    SENSITIVE_REPLY,
    SENSITIVE_USER,
    Conversations,
    fit,
    tokens,
)
from app.pa.speech_acts import Act, classify
from tests.test_conversation_memory import build, say


class SpeechActsTests(unittest.TestCase):
    def test_worries_and_asks_for_a_view_are_discussion(self):
        for text in ("I'm worried about Friday's meeting", "what do you think about Instagram vs LinkedIn?",
                     "should we apply for the Atal grant?", "pros and cons of a paid workshop",
                     "I'm thinking about hiring an intern", "help me decide between the two venues",
                     "kya karna chahiye, sponsor ko reply karu?"):
            self.assertEqual(classify(text).act, Act.DISCUSSION, text)

    def test_only_clear_ideas_are_ideas(self):
        for text in ("idea: a kite-making stall at the fair", "what if we ran a summer camp?",
                     "we should try a drone workshop", "how about a robotics fair with three schools"):
            self.assertEqual(classify(text).act, Act.BRAINSTORM, text)
        for text in ("maybe tomorrow", "lovely weather today", "are there any grants we could look at?",
                     "we should have done that earlier"):
            self.assertNotIn(classify(text).act, (Act.BRAINSTORM, Act.PROPOSAL), text)

    def test_past_tense_alone_is_no_session_report(self):
        for text in ("we did a great job on the pitch", "the meeting happened", "held back 3",
                     "the workshop will be done by 5", "did the workshop happen?"):
            self.assertIsNot(classify(text).act, Act.REPORT, text)
        for text in ("We did the CAD workshop today, about 30 kids", "session ho gaya, 26 bachche aaye the",
                     "workshop done, 30 kids", "conducted a CAD session at Sample School"):
            c = classify(text)
            self.assertEqual((c.act, c.unsure), (Act.REPORT, False), text)
        c = classify("the workshop was amazing")
        self.assertEqual((c.act, c.unsure), (Act.REPORT, True))

    def test_decisions_need_a_real_marker(self):
        for text in ("Decided: pilot in January", "we decided to post daily", "approve the budget for the fair",
                     "we're going with Robotics Club as the name"):
            self.assertEqual(classify(text).act, Act.DECISION, text)
        for text in ("the final draft is attached", "should we go ahead with Acme?", "We haven't decided the date yet",
                     "I'm thinking we finalise it next week", "yep go ahead"):
            self.assertIsNot(classify(text).act, Act.DECISION, text)


class ConversationStoreTests(unittest.TestCase):
    def test_sensitive_turns_are_placeholders(self):
        c = Conversations()
        c.add("dhruva", "photos from the session, Riya and Kabir in front", "Got the photos.")
        c.add("dhruva", "nice", "Thank you, sir.")
        h = c.history("dhruva")
        self.assertEqual(h[0]["content"], SENSITIVE_USER)
        self.assertEqual(h[1]["content"], SENSITIVE_REPLY)
        self.assertEqual(h[2]["content"], "nice")

    def test_folding_keeps_the_newest_and_summarises_without_sensitive_words(self):
        seen = []
        c = Conversations(lambda before, turns: seen.append(turns) or "summary line")
        c.add("p", "consent forms are signed for Kabir", "Noted.", sensitive=True)
        for i in range(KEEP):
            c.add("p", f"turn {i}", f"reply {i}")
        self.assertLessEqual(len(c.turns["p"]), KEEP)
        self.assertEqual(c.summary("p"), "summary line")
        self.assertNotIn("Kabir", " ".join(t.text for t in seen[0]))

    def test_dump_and_load(self):
        c = Conversations()
        c.add("p", "hello", "Hi.")
        c.refer("p", "approval", "r1", "the post draft")
        d = Conversations()
        d.load(c.dump("p"))
        self.assertEqual(d.history("p"), c.history("p"))
        self.assertEqual(d.last_ref("p", "approval")["id"], "r1")
        self.assertIsNone(d.last_ref("p", "work"))

    def test_fit_drops_history_then_context_never_the_rules(self):
        system = "rules " * 100
        history = [{"role": r, "content": "old " * 400} for r in ("user", "assistant") * 6]
        hist, status, msg = fit(system, history, "line\n" * 2000, "hello")
        total = tokens(system) + sum(tokens(m["content"]) + 4 for m in hist) + tokens(status) + tokens(msg)
        self.assertLessEqual(total, CALL_TOKENS)
        self.assertEqual(msg, "hello")
        self.assertTrue(not hist or hist[0]["role"] == "user")


class ConversationFlowTests(unittest.TestCase):
    def setUp(self):
        self.org, _ = build()
        self.router = self.org.router

    def test_a_worry_gets_a_discussion_not_a_backlog_item(self):
        reply = say(self.org, "I'm worried about Friday's meeting")
        self.assertNotIn("Noted as an idea", reply)
        self.assertEqual(reply, "reply 1")
        cap, messages = self.router.talks()[0]
        self.assertEqual(cap, "reason")                          # a reasoning route first, through the router
        self.assertIn("recommend", messages[0]["content"])
        self.assertIn("never plan, schedule or assign", messages[0]["content"])
        self.assertFalse(self.org.open_backlog("strategy"))

    def test_discussion_falls_back_to_a_conversational_route(self):
        self.router.down.add("reason")
        self.assertEqual(say(self.org, "should we apply for the Atal grant?"), "reply 2")
        self.assertEqual([c for c, _ in self.router.talks()], ["reason", "converse"])

    def test_discussion_prompt_allows_labelled_general_knowledge_but_no_invented_facts(self):
        self.assertIn("general knowledge", DISCUSS_PROMPT)
        self.assertIn("never invent", DISCUSS_PROMPT)

    def test_a_plain_statement_gets_a_reply_and_files_nothing(self):
        self.assertEqual(say(self.org, "robotics kits for NGO schools are pricey this year"), "reply 1")
        self.assertEqual(self.router.talks()[0][0], "converse")
        self.assertFalse(self.org.open_backlog("strategy"))

    def test_a_clear_idea_is_filed_and_still_talked_about(self):
        reply = say(self.org, "idea: a kite-making stall at the science fair")
        self.assertTrue(reply.startswith("reply 1"))
        self.assertIn("nothing decided", reply)
        self.assertTrue(self.org.open_backlog("strategy")[0].text.startswith("Idea:"))

    def test_without_any_ai_it_says_so_and_commands_still_work(self):
        self.router.down.update({"converse", "reason", "summarise"})
        reply = say(self.org, "robotics kits for NGO schools are pricey this year")
        self.assertIn("no AI service is answering", reply)
        self.assertIn("'help'", reply)
        self.assertIn("Sessions confirmed", say(self.org, "status"))
        self.assertIn("nothing decided", say(self.org, "idea: a kite-making stall"))

    def test_past_tense_small_talk_opens_no_report(self):
        say(self.org, "we did a great job on the pitch")
        self.assertNotIn("telegram:100", self.org.dispatcher.pending_intake)

    def test_a_weak_report_asks_first(self):
        reply = say(self.org, "the workshop was amazing")
        self.assertIn("Is that a report", reply)
        self.assertNotIn("telegram:100", self.org.dispatcher.pending_intake)
        self.assertIn("Reply yes", say(self.org, "yes"))
        self.assertIn("telegram:100", self.org.dispatcher.pending_intake)

    def test_a_weak_report_can_be_declined(self):
        say(self.org, "the workshop was amazing")
        self.assertEqual(say(self.org, "no"), "Okay, nothing recorded.")
        self.assertNotIn("telegram:100", self.org.dispatcher.pending_intake)

    def test_final_in_passing_starts_no_read_back(self):
        say(self.org, "the final draft is attached")
        self.assertNotIn("telegram:100", self.org.dispatcher.pending)
        self.assertIn("record this as a decision", say(self.org, "Decided: we post three times a week."))

    def test_cancelling_something_else_is_no_session_change(self):
        reply = say(self.org, "I need to cancel my gym plan")
        self.assertNotIn("nothing to change", reply)
        self.assertEqual(reply, "reply 1")

    def test_it_means_the_draft_we_talked_about(self):
        older = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Older post", "ai:test").request
        newer = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Newer post", "ai:test").request
        self.org.conversation.refer("dhruva", "approval", older.id, "the older post")
        say(self.org, "make it shorter")
        self.assertEqual(older.status.value, "changes_requested")
        self.assertEqual(newer.status.value, "pending")

    def test_a_tap_on_a_card_makes_it_the_one_we_mean(self):
        older = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Older post", "ai:test").request
        self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Newer post", "ai:test")
        from app.channels.model import InboundMessage
        self.org.dispatcher.handle(InboundMessage("telegram", "100", text="", button_reply=f"changes:{older.id}"))
        self.assertEqual(self.org.conversation.last_ref("dhruva", "approval")["id"], older.id)

    def test_boundary_still_holds_in_discussion(self):
        reply = say(self.org, "When should I run the next session?")
        self.assertIn("Programme design and scheduling are yours", reply)
        self.assertFalse(self.router.talks())


if __name__ == "__main__":
    unittest.main()
