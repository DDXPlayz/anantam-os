"""Task D: every reply to outreach is sorted, promising leads are flagged, and the funnel exists in words."""
import json
import unittest
from datetime import datetime, timezone

import httpx

from app.departments.outreach import Stage, funnel_words
from app.wiring_brain import org_status
from tests.test_growth import Base, FakeIMAP, fake_ai, mail

LEADS = [("Acme Foundation", "csr@acme.example.org", "Priya Sharma"),
         ("Beta Corp", "csr@beta.example.org", "Arjun Mehta"),
         ("Gamma Trust", "csr@gamma.example.org", "Kavya Rao"),
         ("Delta Ltd", "csr@delta.example.org", "Ravi Gupta"),
         ("Eta Industries", "csr@eta.example.org", "Neha Singh")]


class TestReplySorting(Base):
    def setUp(self):
        super().setUp()
        for org, addr, name in LEADS:
            self.say(100, f"lead: {org} | {addr} | csr | Funds STEM labs in Delhi government schools | {name}")
        self.say(100, "campaign: CSR STEM kits | csr | 3 CSR calls in December")
        self.lane_run()
        card = self.cards(100)[-1]
        self.say(100, button=[b for b in card[1] if b.startswith("approve:")][0])
        self.assertEqual(self.org.outreach.send_due(datetime.now(timezone.utc)), 5)

    def replies(self):
        FakeIMAP.inbox = [
            mail("csr@acme.example.org", "Re: kits", "Yes, happy to talk. Could we set up a call next week?"),
            mail("csr@beta.example.org", "Re: kits", "Thanks. What grades do you work with, and how many schools?"),
            mail("csr@gamma.example.org", "Re: kits", "Unfortunately this is not a fit for our CSR priorities."),
            mail("csr@delta.example.org", "Re: kits", "Please remove me from your list."),
            mail("csr@eta.example.org", "Re: kits", "This sounds lovely, please send more about your work."),
        ]
        counts = self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        return counts

    def lead(self, addr):
        return self.org.outreach.by_email(addr)

    def test_replies_are_sorted_without_ai(self):
        counts = self.replies()
        self.assertEqual(self.lead("csr@acme.example.org").reply_kind, "wants_call")
        self.assertEqual(self.lead("csr@beta.example.org").reply_kind, "question")
        self.assertEqual(self.lead("csr@gamma.example.org").reply_kind, "declined")
        self.assertEqual(self.lead("csr@delta.example.org").reply_kind, "declined")
        self.assertEqual(self.lead("csr@eta.example.org").reply_kind, "interested")
        self.assertEqual(counts["wants_call"], 1)
        # A polite no closes the lead without a job for anyone; a call request is flagged promising.
        self.assertEqual(self.lead("csr@gamma.example.org").stage, Stage.LOST)
        self.assertFalse([h for h in self.org.handoffs.active() if "Gamma" in h.title])
        self.assertTrue(self.lead("csr@acme.example.org").promising)
        self.assertFalse(self.lead("csr@beta.example.org").promising)
        call = [h for h in self.org.handoffs.active() if "Acme" in h.title][0]
        self.assertIn("call", call.why.lower())

    def test_ai_label_wins_when_it_is_valid(self):
        def ai(request):
            body = json.loads(request.content)
            if "Sort this reply" in body["messages"][0]["content"]:
                return httpx.Response(200, json={"choices": [{"message": {"content": "Interested."}}]})
            return fake_ai(request)
        self.org.outreach.router = self.build_router_with(ai)
        FakeIMAP.inbox = [mail("csr@beta.example.org", "Re: kits", "What grades do you work with?")]
        self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.assertEqual(self.lead("csr@beta.example.org").reply_kind, "interested")

    def build_router_with(self, handler):
        from app.config import Settings
        from app.router.adapters import build_router
        return build_router(Settings(), env=self.env, client=httpx.Client(transport=httpx.MockTransport(handler)),
                            claude_lane_active=False)

    def test_funnel_in_words_and_in_the_status(self):
        self.replies()
        f = self.org.outreach.funnel("sponsorship")
        self.assertEqual((f["sent"], f["replied"], f["declined"], f["in_conversation"], f["promising"],
                          f["ready_for_call"]), (5, 5, 2, 3, 2, 1))
        words = funnel_words(f)
        self.assertIn("5 sent, 5 replied, 2 declined, 3 in conversation, 2 promising (1 ready for a call)", words)
        status = org_status(self.org, "dhruva")
        self.assertIn("Sponsorship: 5 sent", status)
        self.assertIn("Promising leads:", status)
        self.assertIn("Acme Foundation (sponsorship, wants a call)", status)
        self.assertNotIn("Yes, happy to talk", status)      # their words stay out of the PA's status

    def test_sorting_survives_a_restart(self):
        self.replies()
        self.org.save_state()
        org2 = self.build()
        lead = org2.outreach.by_email("csr@acme.example.org")
        self.assertEqual((lead.reply_kind, lead.promising), ("wants_call", True))


if __name__ == "__main__":
    unittest.main()
