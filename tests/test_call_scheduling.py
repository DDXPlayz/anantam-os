"""Task E: 'I'm free Thursday after 5' becomes a drafted reply to the lead; approved, sent; their pick is recorded."""
import unittest
from datetime import datetime, timezone

from app.departments.outreach import Stage
from app.departments.scheduling import IST, parse_availability, pick_slot, slot_words
from tests.test_growth import FakeIMAP, FakeSMTP, mail
from tests.test_reply_sorting import TestReplySorting

NOW = datetime(2026, 12, 5, 20, 0, tzinfo=IST)          # a Saturday evening


def at(d, h, m=0):
    return datetime(2026, 12, d, h, m, tzinfo=IST)


class TestParse(unittest.TestCase):
    def test_availability_becomes_concrete_slots(self):
        self.assertEqual(parse_availability("Thursday after 5", NOW), [at(10, 17), at(10, 18)])
        self.assertEqual(parse_availability("thu after 5pm", NOW), [at(10, 17), at(10, 18)])
        self.assertEqual(parse_availability("tomorrow at 4pm", NOW), [at(6, 16)])
        self.assertEqual(parse_availability("on 12/12 between 3 and 5", NOW), [at(12, 15), at(12, 16)])
        self.assertEqual(parse_availability("monday morning", NOW), [at(7, 10), at(7, 11)])
        self.assertEqual(parse_availability("whenever you like", NOW), [])
        self.assertEqual(parse_availability("today at 8pm", NOW), [])            # less than an hour away

    def test_words(self):
        self.assertEqual(slot_words(at(10, 17)), "Thu 10 Dec, 5:00 PM IST")

    def test_their_pick(self):
        slots = [at(10, 17), at(10, 18)]
        self.assertEqual(pick_slot("Thursday at 5 works for me, see you then", slots), at(10, 17))
        self.assertEqual(pick_slot("6pm is good", slots), at(10, 18))
        self.assertEqual(pick_slot("The second one works", slots), at(10, 18))
        self.assertIsNone(pick_slot("Sounds good!", slots))                       # which one? ask a person
        self.assertIsNone(pick_slot("Sorry, neither works. Can we do next week?", slots))
        self.assertEqual(pick_slot("Yes, that works", slots[:1]), at(10, 17))


class TestCallFlow(TestReplySorting):
    """Builds on the five sorted replies: Acme wants a call."""

    def setUp(self):
        super().setUp()
        self.replies()
        self.acme = self.lead("csr@acme.example.org")

    def card(self):
        return self.cards(100)[-1]

    def test_free_becomes_a_reply_sent_only_after_approval(self):
        sent_before = len(FakeSMTP.sent)
        r = self.say(100, "I'm free Thursday after 5")
        self.assertIn("Drafted a reply to Acme Foundation", r)
        text, buttons = self.card()
        self.assertIn("proposing a call", text)
        self.assertIn("5:00 PM IST", text)
        self.assertEqual(len(FakeSMTP.sent), sent_before)                       # nothing before the approval
        self.say(100, button=[b for b in buttons if b.startswith("approve:")][0])
        m = FakeSMTP.sent[-1]
        self.assertEqual(m["To"], "csr@acme.example.org")
        self.assertTrue(m["Subject"].startswith("Re: "))
        self.assertIn("5:00 PM IST", m.get_content())
        self.assertEqual(len(self.acme.proposed_slots), 2)

        # They pick a time: the meeting is recorded with a reminder and an invite; no job for anyone.
        FakeIMAP.inbox = [mail("csr@acme.example.org", "Re: call", "Thursday at 5 works, see you then.")]
        jobs_before = len(self.org.handoffs.active())
        self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        self.assertEqual(self.acme.stage, Stage.MEETING)
        self.assertTrue(self.acme.meeting_at)
        self.assertEqual(len(self.org.handoffs.active()), jobs_before)
        self.assertTrue(any("confirmed" in t and "Acme" in t for to, t, _ in self.tg.sent if to == "100"))
        self.assertIn("Acme Foundation", self.say(100, "calls"))
        self.assertEqual(self.org.outreach.funnel("sponsorship")["meetings"], 1)

    def test_they_cannot_make_it_goes_to_a_person(self):
        self.say(100, "free for acme: tomorrow at 4pm")
        self.say(100, button=[b for b in self.card()[1] if b.startswith("approve:")][0])
        FakeIMAP.inbox = [mail("csr@acme.example.org", "Re: call", "Sorry, that doesn't work. Next week?")]
        self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.assertEqual(self.acme.stage, Stage.REPLIED)
        self.assertEqual(self.acme.proposed_slots, [])

    def test_several_waiting_asks_which_one(self):
        self.lead("csr@eta.example.org").reply_kind = "wants_call"
        r = self.say(100, "I'm free Thursday after 5")
        self.assertIn("Which one?", r)
        self.assertIn("Eta Industries", r)

    def test_no_lead_waiting_says_so_instead_of_guessing(self):
        self.acme.reply_kind = "interested"
        r = self.say(100, "I'm free Thursday after 5")
        self.assertIn("No lead is waiting for call times", r)

    def test_vague_time_asks_again(self):
        self.assertIn("When exactly?", self.say(100, "I'm free sometime soon"))

    def test_approval_survives_a_restart(self):
        self.say(100, "I'm free Thursday after 5")
        rid = [b for b in self.card()[1] if b.startswith("approve:")][0]
        self.org.save_state()
        self.org = self.build()
        self.say(100, button=rid)
        self.assertEqual(FakeSMTP.sent[-1]["To"], "csr@acme.example.org")

    def test_only_people_who_handle_leads(self):
        r = self.say(300, "I'm free Thursday after 5") or ""
        self.assertNotIn("Drafted a reply", r)
        self.assertEqual(self.acme.proposed_slots, [])


# The parent's own tests run in their own module.
del TestReplySorting

if __name__ == "__main__":
    unittest.main()
