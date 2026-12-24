"""Everyday talk: reminders, the to-do list, corrections, simple questions, jobs for the team (ADR-0021)."""
import unittest
from datetime import datetime, time, timedelta, timezone

from app.channels.model import InboundMessage
from app.pa.intents import recognise
from app.pa.when import IST, next_time, understand
from app.wiring_watchdog import not_connected
from app.workflows.approvals import ApprovalStatus
from tests.test_reliability import Org

NOW = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)          # Wed 2 Dec, 11:30 IST


class WhenTest(unittest.TestCase):
    def check(self, cases):
        for text, (at, every) in cases.items():
            got = understand(text, NOW)
            self.assertIsNotNone(got, text)
            self.assertEqual((f"{got.at.astimezone(IST):%d %b %H:%M}", got.every), (at, every), text)

    def test_relative_dates_and_parts_of_the_day(self):
        self.check({"check the oven in 20 minutes": ("02 Dec 11:50", ""),
                    "call Priya in half an hour": ("02 Dec 12:00", ""),
                    "20 minute baad chai": ("02 Dec 11:50", ""), "call mum tonight": ("02 Dec 20:00", ""),
                    "send it tomorrow evening": ("03 Dec 18:00", ""), "kal 5 baje call karna": ("03 Dec 17:00", ""),
                    "pay the fee on 5 Jan": ("05 Jan 09:00", ""),
                    "visit Kalkaji on friday at 10am": ("04 Dec 10:00", "")})

    def test_repeating(self):
        self.check({"check mail every day at 9am": ("03 Dec 09:00", "daily"),
                    "team call every monday at 9": ("07 Dec 09:00", "weekly:0")})
        again = next_time("weekly:0", datetime(2026, 12, 7, 3, 30, tzinfo=timezone.utc), time(9, 0))
        self.assertEqual(f"{again.astimezone(IST):%d %b %H:%M}", "14 Dec 09:00")

    def test_no_time_named(self):
        self.assertIsNone(understand("buy 5 markers", NOW))


class Everyday(Org):
    def ask(self, text, **kw):
        return self.say(self.org, text, **kw) or ""

    def session(self, count=30):
        self.ask(f"session done with {count} kids at Moonlight school")
        self.ask("yes")

    def newest(self):
        return max(self.org.desk.pending(), key=lambda r: r.created_at)

    def test_reminder_without_a_time_is_asked_about(self):
        self.assertIn("When", self.ask("remind me to call Priya"))
        self.assertFalse(self.org.personal_reminders)
        self.ask("tomorrow at 5pm")
        (r,) = self.org.personal_reminders.values()
        self.assertEqual((r["what"], datetime.fromisoformat(r["at"]).astimezone(IST).hour), ("call Priya", 17))

    def test_move_cancel_and_repeat(self):
        self.ask("remind me to call Priya tomorrow at 5pm")
        self.ask("move reminder 1 to 6pm")
        (r,) = self.org.personal_reminders.values()
        self.assertEqual(datetime.fromisoformat(r["at"]).astimezone(IST).hour, 18)
        self.ask("cancel reminder 1")
        self.assertIn("No reminders", self.ask("reminders"))
        self.ask("remind me to check mail every day at 9am")
        later = datetime.now(timezone.utc) + timedelta(days=1, minutes=1)
        self.assertEqual(self.org.send_personal_reminders(later), 1)
        self.assertEqual(len(self.org.reminders_of("dhruva")), 1)               # set again for the next day

    def test_todo_list(self):
        self.assertIn("Added", self.ask("add buy markers to my list"))
        self.assertIn("already", self.ask("add buy markers to my list"))
        self.org.save_state()
        self.assertIn("buy markers", self.say(self.build(), "my list"))
        self.ask("done 1")
        self.assertIn("empty", self.ask("my list"))

    def test_approve_in_words_never_approves(self):
        self.session()
        waiting = [r.id for r in self.org.desk.pending()]
        self.assertTrue(waiting)
        for words in ("approve it", "approve all", "publish it", "approved"):
            self.assertIn("tap on the card", self.ask(words))
        self.assertEqual([r.id for r in self.org.desk.pending()], waiting)
        self.assertFalse([f for f in self.org.facts.all() if f.kind == "decision"])

    def test_corrected_number_replaces_the_draft(self):
        self.session(30)
        old = self.newest()
        self.assertIn("45", self.ask("actually it was 45 kids"))
        self.assertIs(old.status, ApprovalStatus.REJECTED)
        counts = [f.value for f in self.org.facts.all()
                  if f.kind == "participant_count" and self.org.facts.is_current(f.id)]
        self.assertEqual(counts, [45])
        self.assertNotIn("30", self.newest().draft)

    def test_second_count_is_asked_about(self):
        self.assertIn("20", self.ask("session done with 30 kids at Moonlight and 20 at Sunrise"))

    def test_questions_the_records_answer(self):
        self.session()
        self.assertIn("30 students, over 1 session,", self.ask("how many kids have we reached"))
        self.assertIn("dhruva (founder)", self.ask("who is on the team"))
        self.assertIn("can't look that up", self.ask("what's the weather tomorrow"))
        self.assertIn("150", self.ask("what is 15% of 1000"))
        self.assertIn("No leads yet", self.ask("list my leads"))

    def test_say_that_again_skips_an_okay(self):
        first = self.ask("who is on the team")
        self.ask("never mind")
        self.assertEqual(self.ask("say that again"), first)

    def test_job_for_someone_on_the_team(self):
        self.assertIn("Passed on to asha", self.ask("ask Asha to print the posters by friday"))
        (h,) = [h for h in self.org.handoffs.items.values() if h.owner == "asha"]
        self.assertEqual(h.title, "Print the posters by friday")
        self.assertIn("isn't on the team", self.ask("ask Meera to print the posters"))

    def test_volunteer_cannot_give_jobs(self):
        r = self.org.dispatcher.handle(InboundMessage("telegram", "300", text="ask Asha to print the posters"))
        self.assertIn("Only the founder", r)
        self.assertFalse([h for h in self.org.handoffs.items.values() if h.owner == "asha"])

    def test_no_calls_or_messages_to_outsiders(self):
        self.assertIn("can't make phone calls", self.ask("call Mr Mehta"))
        self.assertIn("only message people on the team", self.ask("send a whatsapp to Mr Mehta saying hello"))

    def test_decision_found_by_another_form_of_the_word(self):
        self.ask("decided: post daily on Instagram")
        self.ask("yes")
        self.assertIn("post daily", self.ask("what did we decide about posting"))

    def test_hinglish_sponsors(self):
        self.assertIsNotNone(recognise("sponsors dhundo"))

    def test_health_lists_what_was_never_connected(self):
        gaps = " ".join(not_connected(self.org))
        for word in ("free AI", "Claude", "email", "social"):
            self.assertIn(word, gaps)


if __name__ == "__main__":
    unittest.main()
