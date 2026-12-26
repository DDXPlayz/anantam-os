"""A.R.T.H.U.R. holds a conversation (ADR-0029): every turn (a model's reply or a command's) is kept per person in the
server's database, the model sees the recent turns plus a summary of older ones, and only a compact, relevant slice
of the records goes with each message. Sensitive turns never reach a model as words. All calls go through the
router."""
import os
import tempfile
import unittest

from app.channels.model import InboundMessage
from app.config import Settings
from app.pa.conversation import CALL_TOKENS, HISTORY_TURNS, KEEP, SENSITIVE_USER, tokens
from app.router.policy import CallResult
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


class FakeRouter:
    """Answers every call (unless that capability is `down`) and keeps what it was sent."""
    def __init__(self, down=()):
        self.calls = []
        self.down = set(down)

    def call(self, capability, sensitivity, payload, priority=None):
        self.calls.append((capability, payload["messages"]))
        if capability in self.down:
            return None
        return CallResult("fake", "fake-model", f"reply {len(self.calls)}")

    def talks(self):
        return [(c, m) for c, m in self.calls if c != "summarise"]

    def __getattr__(self, name):          # anything else the org asks of a router
        return lambda *a, **k: None


def build(db=None, router=None):
    db = db or os.path.join(tempfile.mkdtemp(), "a.db")
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=db)
    org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
    org.router = router or FakeRouter()
    return org, db


def say(org, text, chat="100"):
    return org.dispatcher.handle(InboundMessage("telegram", chat, text=text))


class ConversationMemoryTests(unittest.TestCase):
    def setUp(self):
        self.org, self.db = build()
        self.router = self.org.router

    def test_follow_up_sees_the_earlier_turns(self):
        first = say(self.org, "robotics camp in May, I keep coming back to it")
        say(self.org, "and what would it need?")
        cap, messages = self.router.talks()[-1]
        self.assertEqual(cap, "converse")
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        self.assertIn("robotics camp", messages[1]["content"])
        self.assertEqual(messages[2]["content"], first)
        self.assertIn("what would it need?", messages[-1]["content"])

    def test_command_replies_are_remembered_too(self):
        say(self.org, "status")                                    # a command: no model wrote this reply
        say(self.org, "hmm, that looks quiet")
        _, messages = self.router.talks()[-1]
        self.assertEqual(messages[1]["content"], "status")
        self.assertIn("Sessions confirmed", messages[2]["content"])

    def test_each_person_has_their_own_conversation(self):
        say(self.org, "a private thought about the budget")
        say(self.org, "lovely weather today", chat="200")
        _, messages = self.router.talks()[-1]
        self.assertNotIn("budget", " ".join(m["content"] for m in messages))

    def test_memory_is_bounded(self):
        for i in range(KEEP + 10):
            say(self.org, f"thought number {i} about the stall")
        _, messages = self.router.talks()[-1]
        self.assertLessEqual(len(messages), 2 + HISTORY_TURNS)        # system + recent turns + this message
        self.assertLessEqual(len(self.org.conversation.turns["dhruva"]), KEEP)

    def test_older_turns_become_a_summary(self):
        for i in range(KEEP + 2):
            say(self.org, f"thought number {i} about the stall")
        self.assertIn("summarise", [c for c, _ in self.router.calls])  # a free model folds the old turns
        say(self.org, "where were we?")
        system = self.router.talks()[-1][1][0]["content"]
        self.assertIn("Earlier in this conversation (summary)", system)

    def test_summary_without_a_model_is_plain_lines(self):
        self.router.down.add("summarise")
        for i in range(KEEP // 2 + 1):                             # one fold
            say(self.org, f"thought number {i} about the stall")
        self.assertIn("thought number 0", self.org.conversation.summary("dhruva"))

    def test_conversation_survives_a_restart(self):
        say(self.org, "remember the kite idea we talked about at lunch")
        self.org.save_state()
        again, _ = build(self.db)
        say(again, "so, about that")
        _, messages = again.router.talks()[-1]
        self.assertIn("kite idea", " ".join(m["content"] for m in messages[1:-1]))

    def test_session_reports_never_reach_a_model_as_words(self):
        say(self.org, "session done, 31 students at Sample School")
        say(self.org, "anyway, long day")
        _, messages = self.router.talks()[-1]
        history = " ".join(m["content"] for m in messages[1:-1])
        self.assertIn(SENSITIVE_USER, history)
        self.assertNotIn("Sample School", history)
        self.assertNotIn("31 students", history)

    def test_each_message_gets_a_slice_not_the_whole_status(self):
        say(self.org, "lovely weather today")
        status = self.router.talks()[-1][1][-1]["content"]
        self.assertIn("Approvals waiting", status)                 # the core is always there
        self.assertNotIn("Opportunities:", status)                 # unrelated sections are not
        say(self.org, "I'm wondering about competition deadlines this term")
        self.assertIn("Opportunities:", self.router.talks()[-1][1][-1]["content"])

    def test_every_call_stays_under_the_token_budget(self):
        for i in range(30):
            say(self.org, f"long thought {i}: " + "word " * 120)
        say(self.org, "x " * 9000)
        for _, messages in self.router.talks():
            self.assertLessEqual(sum(tokens(m["content"]) + 4 for m in messages), CALL_TOKENS + 50)


if __name__ == "__main__":
    unittest.main()
