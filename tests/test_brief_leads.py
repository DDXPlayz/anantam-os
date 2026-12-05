"""The morning brief carries the lead work: calls coming up, leads waiting for a time, new replies, the funnel."""
from datetime import datetime, timedelta, timezone

from tests.test_call_scheduling import TestCallFlow
from tests.test_growth import FakeIMAP, mail


class TestBriefLeads(TestCallFlow):
    def brief(self):
        before = len(self.tg.sent)
        self.org.morning_brief(datetime.now(timezone.utc))
        return "\n".join(t for to, t, _ in self.tg.sent[before:] if to == "100")

    def test_brief_says_who_wants_a_call_and_the_funnel(self):
        text = self.brief()
        self.assertIn("Acme Foundation wants a call: tell me when you're free", text)
        self.assertIn("5 new replies to outreach (2 declined", text)
        self.assertIn("Sponsorship: 5 sent, 5 replied", text)

    def test_brief_lists_the_booked_call(self):
        self.say(100, "I'm free tomorrow at 4pm")
        self.say(100, button=[b for b in self.card()[1] if b.startswith("approve:")][0])
        FakeIMAP.inbox = [mail("csr@acme.example.org", "Re: call", "Yes, that works. See you then.")]
        self.org.outreach.read_inbox(datetime.now(timezone.utc))
        text = self.brief()
        self.assertIn("Call with Acme Foundation:", text)
        self.assertNotIn("Acme Foundation wants a call", text)

    def test_volunteer_brief_has_no_leads(self):
        self.assertFalse(self.org.access.can("ravi", "leads.handle"))
        data = self.org.brief_data("ravi", datetime.now(timezone.utc) + timedelta(minutes=1))
        self.assertFalse([d for d in data.deadlines + data.moved if "Acme" in d or "Sponsorship" in d])


del TestCallFlow
