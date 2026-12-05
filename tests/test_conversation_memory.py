"""A.R.T.H.U.R. holds a conversation: the conversational model sees the last few exchanges, through the router."""
import os
import tempfile
import unittest

from app.config import Settings
from app.pa.speech_acts import Act
from app.router.policy import CallResult
from app.wiring import build_org
from app.wiring_brain import HISTORY_TURNS
from tests.test_e2e_loop import ENV, FakeSender


class FakeRouter:
    """Answers every call and keeps what it was sent."""
    def __init__(self):
        self.calls = []

    def call(self, capability, sensitivity, payload, priority=None):
        self.calls.append((capability, payload["messages"]))
        return CallResult("fake", "fake-model", f"reply {len(self.calls)}")

    def __getattr__(self, name):          # anything else the org asks of a router
        return lambda *a, **k: None


class ConversationMemoryTests(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.router = self.org.router = FakeRouter()
        self.talk = self.org.dispatcher.responder

    def test_follow_up_sees_the_earlier_turns(self):
        self.assertEqual(self.talk("dhruva", Act.BRAINSTORM, "robotics camp in May"), "reply 1")
        self.talk("dhruva", Act.QUESTION, "what would it need?")
        cap, messages = self.router.calls[-1]
        self.assertEqual(cap, "converse")
        roles = [m["role"] for m in messages]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertIn("robotics camp", messages[1]["content"])
        self.assertEqual(messages[2]["content"], "reply 1")
        self.assertIn("what would it need?", messages[-1]["content"])

    def test_each_person_has_their_own_conversation(self):
        self.talk("dhruva", Act.BRAINSTORM, "a private thought about the budget")
        self.talk("asha", Act.QUESTION, "what is waiting for me?")
        _, messages = self.router.calls[-1]
        self.assertNotIn("budget", " ".join(m["content"] for m in messages))

    def test_memory_is_bounded(self):
        for i in range(HISTORY_TURNS + 4):
            self.talk("dhruva", Act.QUESTION, f"question number {i}?")
        _, messages = self.router.calls[-1]
        self.assertEqual(len(messages), 2 + HISTORY_TURNS * 2)        # system + history + this message


if __name__ == "__main__":
    unittest.main()
