"""Results follow-up, recorded outcomes, and celebration posts for wins."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from PIL import Image

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.opportunities import OppStatus
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


class TestWins(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=env, senders={"telegram": self.tg})
        self.o = self.org.opportunities.add({"name": "Young Changemakers Award", "url": "https://a.example.org",
                                             "deadline": "2027-01-15"}, "test", date(2026, 12, 1))
        self.o.status = OppStatus.SUBMITTED

    def say(self, text, chat="100"):
        r = self.org.dispatcher.handle(InboundMessage("telegram", chat, text=text))
        self.org.deliver()
        return r

    def test_asks_after_deadline_weekly(self):
        before = datetime(2027, 2, 1, 6, tzinfo=timezone.utc)
        self.assertEqual(self.org.ask_results(before), 0)
        after = datetime(2027, 2, 13, 6, tzinfo=timezone.utc)
        self.assertEqual(self.org.ask_results(after), 1)
        self.assertEqual(self.org.ask_results(after + timedelta(days=3)), 0)
        self.assertEqual(self.org.ask_results(after + timedelta(days=7)), 1)
        self.assertTrue(any("Any news from Young Changemakers Award" in t for _, t, _ in self.tg.sent))

    def test_win_records_fact_and_celebration_card(self):
        r = self.say("result: young changemakers | won | national winner")
        self.assertIn("Congratulations", r)
        fact = self.org.facts.current(f"opportunity:{self.o.id}", "outcome")
        self.assertEqual((fact.value, fact.status.value),
                         ("Young Changemakers Award: won (national winner)", "verified"))
        card = [r for r in self.org.desk.pending() if r.drafted_by == "ai:social (celebration)"][0]
        self.assertTrue(card.draft.startswith("We won: Young Changemakers Award!"))
        self.assertEqual(card.needs, "posts.approve_important")
        img = Image.open(self.org.media.assets[card.media[0]].path)
        self.assertEqual(img.size, (1080, 1350))
        self.assertEqual(self.org.ask_results(datetime(2027, 3, 1, tzinfo=timezone.utc)), 0)   # stops asking

    def test_not_selected_no_post(self):
        self.assertIn("not selected", self.say("result: Young Changemakers | not selected"))
        self.assertEqual(self.org.desk.pending(), [])

    def test_partnership_win_celebrated(self):
        self.say("lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools")
        self.say("won: Acme | 10 Arduino kits")
        card = [r for r in self.org.desk.pending() if r.drafted_by == "ai:social (celebration)"][0]
        self.assertTrue(card.draft.startswith("Welcome, Acme Foundation!"))

    def test_bad_format(self):
        self.assertIn("Format:", self.say("result: unknown thing | won"))


if __name__ == "__main__":
    unittest.main()
