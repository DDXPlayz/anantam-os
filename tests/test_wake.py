"""A.R.T.H.U.R. is the PA's name and wake word: optional in a direct chat, required in a group."""
import unittest

from app.channels.model import InboundMessage
from app.channels.telegram import parse_update
from app.pa.wake import split_wake, spoken_name
from tests.test_brain import build

NAME = "A.R.T.H.U.R."


class WakeWord(unittest.TestCase):
    def test_spellings(self):
        for text in ("Arthur, status", "arthur status", "A.R.T.H.U.R. status", "Hey Arthur: status",
                     "ok arthur - status", "ARTHUR! status", "A R T H U R status"):
            self.assertEqual(split_wake(text, NAME), (True, "status"), text)

    def test_misheard_by_voice(self):
        for text in ("Hathor, status", "artur status", "आर्थर status", "Hey Arther, status"):
            self.assertEqual(split_wake(text, NAME), (True, "status"), text)
        self.assertFalse(split_wake("author of the post called", NAME)[0])

    def test_not_the_name(self):
        for text in ("Arthurs bakery called", "status", "tell arthur later", ""):
            self.assertFalse(split_wake(text, NAME)[0], text)

    def test_spoken_name(self):
        self.assertEqual(spoken_name(NAME), "Arthur")


class Dispatching(unittest.TestCase):
    def setUp(self):
        self.org, _ = build()

    def say(self, text, group=False, chat="100"):
        return self.org.dispatcher.handle(InboundMessage("telegram", chat, text=text, group=group))

    def test_name_is_optional_in_direct_chat(self):
        plain, named = self.say("help"), self.say("Arthur, help")
        self.assertEqual(plain, named)
        self.assertIn("A.R.T.H.U.R.", plain)

    def test_just_the_name_greets(self):
        reply = self.say("Arthur")
        self.assertIn(", sir.", reply)

    def test_group_needs_the_name(self):
        self.assertIsNone(self.say("help", group=True))
        self.assertIn("A.R.T.H.U.R.", self.say("Arthur help", group=True))

    def test_group_strangers_get_no_reply(self):
        self.assertIsNone(self.say("Arthur help", group=True, chat="999"))

    def test_telegram_marks_groups(self):
        upd = {"message": {"message_id": 1, "from": {"id": 5}, "chat": {"id": -10, "type": "supergroup"},
                           "text": "Arthur status"}}
        self.assertTrue(parse_update(upd).group)
        upd["message"]["chat"]["type"] = "private"
        self.assertFalse(parse_update(upd).group)


if __name__ == "__main__":
    unittest.main()
