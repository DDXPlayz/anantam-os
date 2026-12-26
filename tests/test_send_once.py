"""An email leaves once, whatever dies or drops at the wrong moment (ADR-0023)."""
import smtplib
import unittest
from datetime import date, datetime, timedelta, timezone

from app.channels.email import EmailError, EmailUnsure, MailboxPool, OutboundEmail, SmtpSender
from app.departments.outreach import Stage
from tests import test_growth as growth


class Server:
    """A mail server that can fail at each point of taking an email."""
    def __init__(self):
        self.sent, self.fail, self.on = [], None, ""

    def __call__(self):
        if self.on == "connect":
            raise self.fail
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        if self.on == "quit":
            raise self.fail
        return False

    def login(self, u, p):
        if self.on == "login":
            raise self.fail

    def send_message(self, msg):
        if self.on == "send":
            raise self.fail
        self.sent.append(msg)
        if self.on == "answer":
            raise self.fail


class SmtpFaults(unittest.TestCase):
    def fault(self, on, exc):
        s = Server()
        s.on, s.fail = on, exc
        SmtpSender("a@x.example", "pw", smtp_factory=s).send(OutboundEmail("b@y.example", "Hi", "Hello"))

    def test_before_the_email_is_handed_over_it_has_not_left(self):
        for on in ("connect", "login"):
            with self.assertRaises(EmailError) as e:
                self.fault(on, OSError("no network"))
            self.assertNotIsInstance(e.exception, EmailUnsure)

    def test_a_refusal_has_not_left(self):
        with self.assertRaises(EmailError) as e:
            self.fault("send", smtplib.SMTPRecipientsRefused({}))
        self.assertNotIsInstance(e.exception, EmailUnsure)

    def test_a_drop_while_the_server_takes_it_is_unsure(self):
        for exc in (smtplib.SMTPServerDisconnected("gone"), TimeoutError()):
            with self.assertRaises(EmailUnsure):
                self.fault("send", exc)

    def test_a_fault_while_saying_goodbye_is_still_sent(self):
        self.fault("quit", smtplib.SMTPServerDisconnected("gone"))

    def test_an_unsure_email_counts_towards_the_mailbox_limit(self):
        s = Server()
        s.on, s.fail = "send", TimeoutError()
        pool = MailboxPool([SmtpSender("a@x.example", "pw", smtp_factory=s)], [], lambda *a: 1)
        with self.assertRaises(EmailUnsure):
            pool.send(OutboundEmail("b@y.example", "Hi", "Hello"))
        with self.assertRaises(EmailError):
            pool.choose()


class PowerCut(BaseException):
    """The computer stops: nothing after this line runs, not even error handling that expects an Exception."""


TODAY = datetime(2026, 12, 2, 5, tzinfo=timezone.utc)


class LeavesOnce(growth.Base):
    def setUp(self):
        super().setUp()
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools | Priya")
        self.say(100, "campaign: CSR STEM kits | csr | 3 CSR calls in December")
        self.lane_run()
        self.say(100, button=[b for b in self.cards(100)[-1][1] if b.startswith("approve:")][0])
        self.server = Server()
        self.org.outreach.smtp.smtp_factory = self.server

    def lead(self):
        return next(iter(self.org.outreach.leads.values()))

    def restart(self):
        """The same database, opened by a new process. What the old one still held in memory is lost."""
        self.tg.sent.clear()
        self.org = self.build()
        self.org.outreach.smtp.smtp_factory = self.server
        self.server.on = ""

    def cut_off(self, on):
        self.server.on, self.server.fail = on, PowerCut()
        with self.assertRaises(PowerCut):
            self.org.outreach.send_due(TODAY)

    def test_power_cut_after_the_email_left(self):
        self.cut_off("answer")
        self.assertEqual(len(self.server.sent), 1)
        self.restart()
        self.assertEqual(self.lead().stage, Stage.CONTACTED)          # as if it had been saved
        self.assertEqual(self.org.outreach.send_due(TODAY), 0)
        self.assertEqual(len(self.server.sent), 1)
        self.org.deliver()
        said = [t for to, t, _ in self.tg.sent if to == "100"]
        self.assertTrue(any("I was cut off" in t and "csr@acme.example.org" in t for t in said), said)
        self.restart()                                                # and it is said once
        self.org.deliver()
        self.assertFalse([t for _, t, _ in self.tg.sent if "cut off" in t])

    def test_power_cut_after_the_email_was_confirmed_but_before_the_lead_was_saved(self):
        self.assertEqual(self.org.outreach.send_due(TODAY), 1)         # nothing saved the lead after this
        self.restart()
        self.assertEqual(self.lead().stage, Stage.CONTACTED)
        self.assertEqual(len(self.lead().touches), 1)
        self.org.deliver()
        self.assertFalse([t for _, t, _ in self.tg.sent if "cut off" in t])      # nothing to doubt
        self.assertEqual(self.org.outreach.send_due(TODAY), 0)

    def test_the_follow_up_still_goes_on_its_day_in_the_same_thread(self):
        self.cut_off("answer")
        self.restart()
        self.assertEqual(self.org.outreach.send_due(TODAY + timedelta(days=4)), 1)
        self.assertEqual(self.server.sent[1]["In-Reply-To"], self.server.sent[0]["Message-ID"])
        self.assertEqual(self.lead().follow_ups, 1)

    def test_a_dropped_connection_is_not_tried_again_and_is_said(self):
        self.server.on, self.server.fail = "answer", TimeoutError()
        self.org.outreach.send_due(TODAY)
        self.server.on = ""
        self.assertEqual(self.org.outreach.send_due(TODAY), 0)
        self.assertEqual(len(self.server.sent), 1)
        self.org.deliver()
        self.assertTrue([t for _, t, _ in self.tg.sent if "won't send it again" in t])

    def test_a_refused_email_can_be_tried_again(self):
        self.server.on, self.server.fail = "login", OSError("no network")
        self.assertEqual(self.org.outreach.send_due(TODAY), 0)
        self.assertEqual(self.lead().stage, Stage.QUEUED)
        self.server.on = ""
        self.assertEqual(self.org.outreach.send_due(TODAY), 1)

    def test_an_approved_reply_leaves_once(self):
        o, lead = self.org.outreach, self.lead()
        founder = self.org.dispatcher.team["telegram:100"]
        for _ in range(2):
            self.assertTrue(o.send_reply(lead, "Re: call", "Friday at 4?", date.today(), founder, key="call:abc"))
        self.assertEqual(len(self.server.sent), 1)
        self.assertEqual(len(lead.touches), 1)

    def test_opting_out_while_the_list_is_being_worked_through(self):
        o, lead = self.org.outreach, self.lead()
        real = o.why_line

        def why(ld):                                                  # their "no thanks" arrives during the AI's turn
            lead.stage = Stage.OPTED_OUT
            return real(ld)
        o.why_line = why
        self.assertEqual(o.send_due(TODAY), 0)
        self.assertEqual(self.server.sent, [])


if __name__ == "__main__":
    unittest.main()
