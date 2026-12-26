"""D4: every day's emails come to the founder as one batch until trust is earned."""
import unittest
from datetime import datetime, timedelta, timezone

from app.workflows.approvals import ApprovalStatus
from app.workflows.autonomy import THRESHOLD
from tests.test_growth import Base, FakeSMTP

EVENING = datetime(2026, 12, 2, 13, 53, tzinfo=timezone.utc)        # 19:23 IST
MORNING = datetime(2026, 12, 3, 5, 7, tzinfo=timezone.utc)          # 10:37 IST next day


class Batch(Base):
    def setUp(self):
        super().setUp()
        self.env.pop("EMAIL_REVIEW", None)
        self.org = self.build()

    def ready(self, n=3):
        for i in range(n):
            self.say(100, f"lead: Org {i} Foundation | csr{i}@org{i}.example.org | csr | "
                          f"Funds STEM labs in Delhi government schools | Priya")
        r = self.say(100, "campaign: CSR STEM kits | csr | 3 CSR calls in December")
        self.assertIn("Claude will write it", r)
        self.lane_run()
        approve = [b for b in self.cards(100)[-1][1] if b.startswith("approve:")][0]
        self.say(100, button=approve)

    def batch(self):
        rid = self.org.build_email_batch(EVENING)
        self.org.deliver()
        return rid

    def test_nothing_sends_before_the_batch_is_approved(self):
        self.ready()
        self.assertTrue(self.org.outreach.review_batches)
        self.assertEqual(self.org.outreach.send_due(MORNING), 0)
        self.assertEqual(FakeSMTP.sent, [])

    def test_batch_card_then_send_exactly_those(self):
        self.ready()
        rid = self.batch()
        r = self.org.desk.requests[rid]
        self.assertEqual(r.needs, "decisions.founder")
        self.assertIn("3 emails (3 first emails, 0 follow-ups)", r.draft)
        self.assertEqual(r.draft.count("--- To "), 3)                   # every email in full for the dashboard
        chat = self.cards(100)[-1]
        self.assertIn("Two samples below", chat[0])
        self.assertIn(f"approve:{rid}", chat[1])
        self.assertIsNone(self.org.build_email_batch(EVENING))           # one batch at a time
        self.say(100, button=f"approve:{rid}")
        self.assertEqual(self.org.outreach.send_due(MORNING), 3)
        self.assertEqual(self.org.outreach.cleared, {})
        self.say(100, "lead: Late Org | late@late.example.org | csr | Funds STEM labs in Delhi schools | Ravi")
        self.assertEqual(self.org.outreach.send_due(MORNING), 0)          # added after the batch: next batch

    def test_reject_sends_nothing_and_they_come_back(self):
        self.ready(2)
        rid = self.batch()
        self.say(100, button=f"reject:{rid}")
        self.assertEqual(self.org.outreach.send_due(MORNING), 0)
        again = self.batch()
        self.assertIsNotNone(again)
        self.assertIn("2 emails", self.org.desk.requests[again].draft)

    def test_change_goes_to_claude_for_the_campaign(self):
        self.ready(1)
        rid = self.batch()
        self.say(100, button=f"changes:{rid}")
        self.assertIn("new draft", self.say(100, "Too formal; mention the Arduino kits"))
        job = self.org.lane.claim_next()
        self.assertEqual(job.kind, "outreach.campaign")
        self.assertIn("Too formal; mention the Arduino kits", job.context)

    def test_volunteer_cannot_approve(self):
        self.ready(1)
        rid = self.batch()
        self.assertIn("can't approve", self.say(300, button=f"approve:{rid}"))

    def test_earns_autonomy_then_heads_up_and_stop(self):
        self.ready(1)
        lead = next(iter(self.org.outreach.leads.values()))
        for _ in range(THRESHOLD):
            rid = self.batch()
            self.say(100, button=f"approve:{rid}")
            self.org.outreach.cleared.clear()                           # pretend it went out; same lead again
        ask = [r for r in self.org.desk.pending() if r.action.kind == "autonomy"]
        self.assertEqual(len(ask), 1)
        self.assertIn("daily email batches", ask[0].draft)
        self.say(100, button=f"approve:{ask[0].id}")
        rid = self.batch()
        r = self.org.desk.requests[rid]
        self.assertIs(r.status, ApprovalStatus.APPROVED)
        heads = [t for _, t, _ in self.tg.sent if t.startswith("Heads-up") and "tomorrow morning" in t]
        self.assertEqual(len(heads), 1)
        self.assertIn(self.org.outreach.review_key(lead, "email"), self.org.outreach.cleared)
        self.assertIn("Stopped", self.say(100, button=f"veto:{rid}"))
        self.assertEqual(self.org.outreach.cleared, {})
        self.assertEqual(self.org.outreach.send_due(MORNING + timedelta(hours=1)), 0)

    def test_sends_the_approved_words_not_a_new_draft(self):
        self.ready(2)
        rid = self.batch()
        approved = {i["to"]: (i["subject"], i["body"]) for i in self.org.email_batches[rid]}
        self.say(100, button=f"approve:{rid}")
        o = self.org.outreach
        o.why_line = lambda lead: "A DIFFERENT LINE THE FOUNDER NEVER SAW."    # a model asked again would differ
        c = next(iter(o.campaigns.values()))
        c.body = c.body + "\nP.S. edited after approval"
        self.assertEqual(o.send_due(MORNING), 2)
        self.assertEqual(len(FakeSMTP.sent), 2)
        for m in FakeSMTP.sent:
            subject, body = approved[m["To"]]
            self.assertEqual(m["Subject"], subject)
            text = m.get_body(("plain",)).get_content()
            self.assertIn(body.splitlines()[2], text)
            self.assertNotIn("DIFFERENT LINE", text)
            self.assertNotIn("edited after approval", text)

    def test_no_stored_words_means_no_send(self):
        self.ready(1)
        lead = next(iter(self.org.outreach.leads.values()))
        o = self.org.outreach
        o.cleared[o.review_key(lead, "email")] = {}                      # cleared, but nobody saw any words
        self.assertEqual(o.send_due(MORNING), 0)
        self.assertEqual(FakeSMTP.sent, [])
        rid = self.batch()                                               # it comes up in the next batch
        self.assertIn("1 emails", self.org.desk.requests[rid].draft)

    def test_older_saves_without_words_wait_for_the_next_batch(self):
        self.ready(1)
        lead = next(iter(self.org.outreach.leads.values()))
        key = self.org.outreach.review_key(lead, "email")
        self.org.journal.put_record("email_review", "state", {"batches": {}, "cleared": [key]})
        self.org.save_state = lambda: None
        again = self.build()
        self.assertEqual(again.outreach.cleared, {})

    def test_approved_follow_up_sends_its_approved_words(self):
        self.ready(1)
        rid = self.batch()
        self.say(100, button=f"approve:{rid}")
        o = self.org.outreach
        self.assertEqual(o.send_due(MORNING), 1)
        later = MORNING + timedelta(days=4)
        o.send_due(later)                                                # not cleared yet: nothing goes
        self.assertEqual(len(FakeSMTP.sent), 1)
        rid = self.org.build_email_batch(later - timedelta(hours=10))
        self.org.deliver()
        item = self.org.email_batches[rid][0]
        self.assertEqual(item["kind"], "follow_up")
        self.say(100, button=f"approve:{rid}")
        c = next(iter(o.campaigns.values()))
        c.follow_up_1 = "Changed after approval"
        self.assertEqual(o.send_due(later), 1)
        text = FakeSMTP.sent[-1].get_body(("plain",)).get_content()
        self.assertIn(item["body"].splitlines()[0], text)
        self.assertNotIn("Changed after approval", text)

    def test_campaign_mode_skips_batches(self):
        self.env["EMAIL_REVIEW"] = "campaign"
        self.org = self.build()
        self.ready(1)
        self.assertIsNone(self.org.build_email_batch(EVENING))
        self.assertEqual(self.org.outreach.send_due(MORNING), 1)


if __name__ == "__main__":
    unittest.main()
