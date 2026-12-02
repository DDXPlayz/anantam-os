"""Weekly founder report: counted from records, sent by email (when set up) and in chat."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender
from tests.test_growth import FakeSMTP


class TestWeeklyReport(unittest.TestCase):
    def test_counts_and_delivery(self):
        FakeSMTP.sent = []
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   OUTREACH_EMAIL="out@anantam.example", OUTREACH_APP_PASSWORD="app-pass",
                   FOUNDER_EMAIL="founder@example.org")
        tg = FakeSender()
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        org.outreach.smtp.smtp_factory = FakeSMTP
        d = org.dispatcher
        for n in ("21", "19"):
            d.handle(InboundMessage("telegram", "100", text=f"session done, {n} students"))
            d.handle(InboundMessage("telegram", "100", text="yes"))
        org.outreach.add_lead("Acme", "a@acme.example.org", "csr", "Funds STEM labs in Delhi schools", "test")
        from app.workflows.handoffs import Handoff
        org.handoffs.create(Handoff("Open the LinkedIn page", "x", ["a"], "accounts.open", "pipeline:linkedin"))

        body = org.founder_report(datetime.now(timezone.utc) + timedelta(minutes=1))
        self.assertIn("2 session(s) confirmed, 40 students", body)
        self.assertIn("2 draft(s)", body)
        self.assertIn("found 1", body)
        self.assertIn("Open: Open the LinkedIn page", body)
        self.assertEqual(FakeSMTP.sent[-1]["To"], "founder@example.org")
        self.assertTrue(FakeSMTP.sent[-1]["Subject"].startswith("Anantam weekly report"))
        self.assertTrue(any(to == "100" and t.startswith("Anantam weekly report") for to, t, _ in tg.sent))

    def test_old_sessions_not_counted(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        org.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 30 students"))
        org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
        body = org.founder_report(datetime.now(timezone.utc) + timedelta(days=9))
        self.assertIn("No sessions confirmed this week", body)


if __name__ == "__main__":
    unittest.main()
