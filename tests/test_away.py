"""Away mode (task F): only urgent items reach the away founder, the rest comes as one daily digest."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.channels.senders import Button
from app.config import Settings
from app.pa.away import parse_away, urgent_reason
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender

SAT = date(2026, 12, 5)


def build(env=None):
    env = env or dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    tg = FakeSender()
    return build_org(Settings(), env=env, senders={"telegram": tg}), tg, env


def say(org, text, chat="100"):
    return org.dispatcher.handle(InboundMessage("telegram", chat, text=text))


def later(org, minutes=11):
    """Move the clock past the 'talking to the PA' window."""
    at = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    org.away_clock = lambda: at
    return at


def to(tg, chat="100"):
    return [text for who, text, _ in tg.sent if who == chat]


class TestUrgentRules(unittest.TestCase):
    def test_urgent(self):
        cases = {
            "The sponsor says the payment of ₹25,000 bounced": "money",
            "Invoice from the venue is overdue": "money",
            "The CA needs the 80G registration papers by Friday": "legal or registration",
            "A parent called about Friday's session": "children",
            "One of the students was hurt during the robotics session": "children",
            "A journalist from The Hindu wants an interview": "press",
            "Something needs a look: the Telegram token expired": "system failure",
            "Their message:\n\nCould we have a quick call tomorrow afternoon?": "a lead wants a call soon",
            "Can we meet on Monday?": "a lead wants a call soon",          # Saturday -> Monday is 2 days
            "Happy to speak on 6/12": "a lead wants a call soon",
        }
        for text, reason in cases.items():
            with self.subTest(text=text):
                self.assertEqual(urgent_reason(text, SAT), reason)

    def test_not_urgent(self):
        for text in ("Post for instagram: 18 students built line-following robots today!",
                     "Mandate finished (sponsors): 40 emails, 3 replies",
                     "Lead scout: 12 new leads found.",
                     "Can we meet on Thursday?",                              # 5 days away
                     "Any news from the science fair?"):
            with self.subTest(text=text):
                self.assertIsNone(urgent_reason(text, SAT))

    def test_parse_away(self):
        self.assertEqual(parse_away("I'm away until Sunday", SAT), (True, date(2026, 12, 6), None))
        self.assertEqual(parse_away("Arthur, I'm travelling till 10/12", SAT), (True, date(2026, 12, 10), None))
        self.assertEqual(parse_away("I'll be away for 3 days", SAT), (True, date(2026, 12, 8), None))
        self.assertEqual(parse_away("away mode on", SAT), (True, None, None))
        self.assertEqual(parse_away("I'm away", SAT), (True, None, None))
        self.assertFalse(parse_away("I'm off to the market", SAT)[0])
        self.assertFalse(parse_away("how was the session?", SAT)[0])
        matched, _, problem = parse_away("I'm away until whenever", SAT)
        self.assertTrue(matched)
        self.assertIn("didn't catch the date", problem)
        self.assertIn("already started", parse_away("I'm away until 5/12", SAT)[2])
        self.assertEqual(parse_away("I'm away until 3/1", date(2026, 12, 28))[1], date(2027, 1, 3))


class TestAwayMode(unittest.TestCase):
    def go_away(self, org, days=4):
        back = (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%d/%m")
        return say(org, f"I'm away until {back}")

    def test_only_urgent_reaches_the_founder(self):
        org, tg, _ = build()
        r = self.go_away(org)
        self.assertIn("Away mode is on until", r)
        self.assertIn("No acting founder is set", r)
        later(org)
        org.tell_founders("Mandate finished (sponsors): 40 emails, 3 replies.")
        org.tell_founders("Something needs a look: the outreach inbox can't reach the mail server.")
        org.message("asha", "Reminder: post the reel tonight.")            # other people: unchanged
        org.deliver()
        mine = to(tg)
        self.assertEqual(len(mine), 1)
        self.assertTrue(mine[0].startswith("Urgent while you're away (system failure)"))
        self.assertEqual(to(tg, "200"), ["Reminder: post the reel tonight."])
        self.assertEqual(len(org.away["dhruva"]["held"]), 1)

    def test_card_and_its_copy_escalate_together(self):
        org, tg, _ = build()
        self.go_away(org)
        later(org)
        org.message("dhruva", "Reply to Priya at Acme\n\nThey want a call.", [Button("done:1", "Done")])
        org.message("dhruva", "Their message:\n\nCould we talk tomorrow at 4?")
        org.deliver()
        mine = to(tg)
        self.assertEqual(len(mine), 2)
        self.assertIn("a lead wants a call soon", mine[0])

    def test_talking_to_the_pa_still_works_while_away(self):
        org, tg, _ = build()
        self.go_away(org)
        later(org, minutes=2)                                             # still in the conversation
        org.tell_founders("Lead scout: 12 new leads found.")
        org.deliver()
        self.assertEqual(to(tg), ["Lead scout: 12 new leads found."])

    def test_daily_digest_replaces_the_brief_and_back_ends_it(self):
        org, tg, _ = build()
        self.go_away(org)
        at = later(org)
        org.tell_founders("Mandate finished (sponsors): 40 emails, 3 replies.")
        org.tell_founders("Lead scout: 12 new leads found.")
        org.deliver()
        self.assertEqual(to(tg), [])
        job = next(j for j in org.scheduler.jobs if j.name == "morning_brief")
        job.run(at)
        mine = to(tg)
        self.assertEqual(len(mine), 1)
        self.assertIn("Your daily digest", mine[0])
        self.assertIn("Mandate finished", mine[0])
        self.assertIn("Lead scout", mine[0])
        self.assertEqual(org.away["dhruva"]["held"], [])
        org.tell_founders("Weekly plan drafted.")
        org.deliver()
        r = say(org, "I'm back")
        self.assertIn("Away mode is off", r)
        self.assertIn("Weekly plan drafted", r)
        self.assertNotIn("dhruva", org.away)
        later(org, minutes=30)
        org.tell_founders("Lead scout: 3 new leads found.")
        org.deliver()
        self.assertEqual(to(tg)[-1], "Lead scout: 3 new leads found.")
        self.assertIn("weren't in away mode", say(org, "I'm back"))

    def test_quiet_day_digest(self):
        org, tg, _ = build()
        self.go_away(org)
        at = later(org)
        next(j for j in org.scheduler.jobs if j.name == "morning_brief").run(at)
        self.assertIn("All quiet", to(tg)[0])

    def test_acting_founder_gets_the_work(self):
        org, tg, _ = build()
        until = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%d/%m")
        self.assertIn("asha is acting founder", say(org, f"acting founder: asha until {until}"))
        r = self.go_away(org)
        self.assertIn("asha is acting founder and gets the approval cards", r)
        at = later(org)
        org.tell_founders("Weekly plan drafted.")
        org.deliver()
        self.assertEqual(to(tg), [])
        self.assertEqual(to(tg, "200"), ["Weekly plan drafted."])
        next(j for j in org.scheduler.jobs if j.name == "morning_brief").run(at)
        self.assertIn("asha is acting founder until", to(tg)[0])
        self.assertTrue(any("Good" in t or "morning" in t.lower() for t in to(tg, "200")[1:]))   # asha's brief

    def test_ends_on_the_day_they_are_back_and_survives_restart(self):
        org, tg, env = build()
        self.go_away(org, days=2)
        later(org)
        org.tell_founders("Lead scout: 12 new leads found.")
        org.deliver()
        org2, tg2, _ = build(env)
        self.assertEqual(len(org2.away["dhruva"]["held"]), 1)
        later(org2, minutes=60 * 24 * 3)
        org2.deliver()
        self.assertNotIn("dhruva", org2.away)
        self.assertIn("Welcome back", to(tg2)[0])
        self.assertIn("Lead scout", to(tg2)[0])

    def test_only_founders(self):
        org, _, _ = build()
        self.assertIn("Away mode is for founders", say(org, "I'm away until Sunday", "300"))
        self.assertNotIn("ravi", org.away)


if __name__ == "__main__":
    unittest.main()
