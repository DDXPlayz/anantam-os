"""D5: accounts and permissions are modular, managed by A.R.T.H.U.R. from chat, and survive restarts."""
import os
import tempfile
import unittest

from app.channels.model import InboundMessage
from app.config import Settings
from app.wiring import build_org
from app.wiring_accounts import parse_permissions
from tests.test_e2e_loop import ENV, FakeSender


class Accounts(unittest.TestCase):
    def setUp(self):
        self.env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = self.build()

    def build(self):
        return build_org(Settings(), env=self.env, senders={"telegram": FakeSender()})

    def say(self, text, chat="100", group=False):
        return self.org.dispatcher.handle(InboundMessage("telegram", chat, text=text, group=group))

    def invite(self, name="Neha", role="social media lead"):
        reply = self.say(f"new account: {name} | {role}")
        self.assertIn("Account made", reply)
        return reply.split("send: join ")[1].split()[0]

    def test_invite_and_join(self):
        code = self.invite()
        self.assertIn("didn't work", self.say("join WRONG123", chat="555"))
        welcome = self.say(f"join {code}", chat="555")
        self.assertIn("Welcome, Neha", welcome)
        self.assertEqual(self.org.dispatcher.team["telegram:555"], "neha")
        self.assertTrue(self.org.access.can("neha", "posts.approve_routine"))
        self.assertIn("didn't work", self.say(f"join {code}", chat="556"))      # used once
        self.assertIn("A.R.T.H.U.R.", self.say("help", chat="555"))            # now a team member

    def test_join_attempts_are_limited_and_groups_ignored(self):
        for _ in range(5):
            self.say("join BAD00000", chat="777")
        self.assertNotIn("didn't work", self.say("join BAD00000", chat="777") or "")
        code = self.invite()
        self.assertIsNone(self.say(f"join {code}", chat="778", group=True))

    def test_give_take_and_describe_in_plain_words(self):
        code = self.invite("Kabir", "volunteer")
        self.say(f"join {code}", chat="600")
        self.assertIn("handle leads", self.say("give Kabir: handle leads, approve routine posts"))
        self.assertTrue(self.org.access.can("kabir", "leads.handle"))
        reply = self.say("take from Kabir: approve routine posts")
        self.assertIn("Removed 1", reply)
        self.assertFalse(self.org.access.can("kabir", "posts.approve_routine"))
        self.assertIn("view posts", self.say("access Kabir"))

    def test_custom_role(self):
        self.assertIn("Role event lead made", self.say("new role: event lead = view posts, handle leads"))
        code = self.invite("Riya", "event lead")
        self.say(f"join {code}", chat="610")
        self.assertTrue(self.org.access.can("riya", "leads.handle"))
        self.assertFalse(self.org.access.can("riya", "posts.approve_routine"))
        self.assertIn("event lead", self.say("roles"))

    def test_founder_access_never_from_chat(self):
        self.assertIn("can't be given", self.say("new account: X | founder"))
        code = self.invite("Om", "volunteer")
        self.say(f"join {code}", chat="620")
        self.assertIn("can't be given", self.say("give Om: founder decisions"))
        self.assertIn("taken, or it includes founder", self.say("new role: boss = founder decisions"))
        code = self.invite("Meera", "co founder")                         # co-founders can manage people
        self.say(f"join {code}", chat="630")
        self.assertIn("can't be changed", self.say("take from dhruva: approve routine posts", chat="630"))
        self.assertTrue(self.org.access.can("dhruva", "posts.approve_routine"))

    def test_only_people_managers(self):
        self.assertIn("Only someone who manages people", self.say("new account: Z | volunteer", chat="300"))

    def test_survives_restart(self):
        self.say("new role: event lead = view posts, handle leads")
        code = self.invite("Riya", "event lead")
        self.say(f"join {code}", chat="610")
        self.say("take from Riya: view posts")
        self.org.save_state()
        again = self.build()
        self.assertEqual(again.dispatcher.team["telegram:610"], "riya")
        self.assertTrue(again.access.can("riya", "leads.handle"))
        self.assertFalse(again.access.can("riya", "posts.view"))
        self.assertIn("event_lead", again.accounts["roles"])

    def test_parse(self):
        self.assertEqual(parse_permissions("handle leads and leads.view, approve routine posts"),
                         (["leads.handle", "leads.view", "posts.approve_routine"], []))
        self.assertEqual(parse_permissions("fly to the moon")[1], ["fly to the moon"])


if __name__ == "__main__":
    unittest.main()
