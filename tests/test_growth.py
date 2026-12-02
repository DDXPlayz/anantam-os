"""Leads, follow-ups, replies, hand-offs and opportunities, end to end, offline with fakes."""
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage

import httpx

from app.channels.email import OPT_OUT_LINE, EmailError, ImapReader, SmtpSender, parse_email
from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.opportunities import OppStatus
from app.departments.outreach import Stage, parse_campaign
from app.router.adapters import build_router
from app.wiring import build_org
from app.workflows.handoffs import HandoffStatus
from tests.test_e2e_loop import ENV, FakeSender

CAMPAIGN = """SUBJECT: STEM kits for {org}'s CSR programme
BODY:
Hi {first_name},

{why_line} We're Anantam, a student-led team running hands-on STEM sessions in NGO schools in Delhi.
Would {org} be open to a 15-minute call about supporting Arduino kits?

Team Anantam
FOLLOWUP1:
Hi {first_name}, just bringing this to the top of your inbox. Team Anantam
FOLLOWUP2:
Hi {first_name}, last note from us. Happy to share more anytime. Team Anantam"""

PACK = """Q: Organisation name
A: Anantam
Q: Describe your project
A: Hands-on STEM for grades 6-10. [Add latest numbers]
Q: Documents to keep ready
A: ID proof of the team lead; photos of sessions."""

PAGE = "<html><body><h1>Youth awards 2027</h1><p>The Young Changemakers Award is open to youth-led groups.</p>" \
       "<script>tracking()</script><p>Deadline 15 January 2027.</p></body></html>"
OPPS_JSON = json.dumps([
    {"name": "Young Changemakers Award", "kind": "award", "url": "https://awards.example.org/apply",
     "deadline": "2027-01-15", "eligibility": "Youth-led groups aged 9-25", "needs_registration": False,
     "fit": 9, "why": "Recognises youth-led social impact"},
    {"name": "Old Grant", "kind": "grant", "url": "https://old.example.org", "deadline": "2020-01-01", "fit": 9}])
LEADS_JSON = json.dumps([{"org": "Acme Foundation", "email": "csr@acme.example.org", "kind": "csr",
                          "contact_name": "Priya Sharma", "why": "Funds STEM labs in Delhi government schools"}])


class FakeSMTP:
    sent = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, u, p):
        if p != "app-pass":
            raise OSError("auth")

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


class FakeIMAP:
    inbox: list[bytes] = []

    def login(self, u, p):
        pass

    def select(self, box):
        pass

    def uid(self, cmd, *args):
        if cmd == "search":
            return "OK", [" ".join(str(i + 1) for i in range(len(FakeIMAP.inbox))).encode()]
        i = int(args[0]) - 1
        return "OK", [(b"1 (RFC822)", FakeIMAP.inbox[i])]

    def logout(self):
        FakeIMAP.inbox = []


def mail(frm, subject, body, **headers):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = frm, "outreach@anantam.example", subject, "<r1@x>"
    for k, v in headers.items():
        m[k.replace("_", "-")] = v
    m.set_content(body)
    return m.as_bytes()


def fake_ai(request):
    body = json.loads(request.content)
    system = body["messages"][0]["content"] if body["messages"] else ""
    if "List the opportunities" in system:
        out = OPPS_JSON
    elif "List organisations" in system:
        out = LEADS_JSON
    elif "Rewrite the note" in system:
        out = "We saw that Acme Foundation funds STEM labs in Delhi government schools."
    elif "Draft a short, warm reply" in system:
        out = "Hi Priya, thank you! [Add a time for the call]. Warm regards, Team Anantam"
    else:
        out = "ok"
    return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})


class Base(unittest.TestCase):
    def setUp(self):
        FakeSMTP.sent, FakeIMAP.inbox = [], []
        self.path = os.path.join(tempfile.mkdtemp(), "aos.db")
        self.env = dict(ENV, EMAIL_REVIEW="campaign", AOS_DB_PATH=self.path, OUTREACH_EMAIL="outreach@anantam.example",
                        OUTREACH_APP_PASSWORD="app-pass", TEAM_IDS=ENV["TEAM_IDS"] + ",telegram:400=meera",
                        TEAM_ROLES=ENV["TEAM_ROLES"] + ",meera=co_manager")
        self.tg = FakeSender()
        self.org = self.build()

    def build(self):
        router = build_router(Settings(), env=self.env, client=httpx.Client(transport=httpx.MockTransport(fake_ai)),
                              claude_lane_active=False)
        org = build_org(Settings(), env=self.env, router=router, senders={"telegram": self.tg})
        org.outreach.smtp.smtp_factory = FakeSMTP
        org.outreach.imap.imap_factory = FakeIMAP
        return org

    def say(self, chat_id, text=None, button=None):
        r = self.org.dispatcher.handle(InboundMessage("telegram", str(chat_id), text=text or "", button_reply=button))
        self.org.deliver()
        return r

    def lane_run(self):
        """What the founder's Claude Code does: take each job and answer it."""
        while (job := self.org.lane.claim_next()) is not None:
            answer = CAMPAIGN if job.kind == "outreach.campaign" else PACK if job.kind == "opportunity.pack" else ""
            self.org.lane.complete(job.id, answer)
            self.org.deliver()

    def cards(self, chat_id):
        return [(t, b) for to, t, b in self.tg.sent if to == str(chat_id) and b]


class TestLeads(Base):
    def approve_campaign(self):
        r = self.say(100, "campaign: CSR STEM kits | csr | 3 CSR calls in December")
        self.assertIn("Claude will write it", r)
        self.lane_run()
        card = self.cards(100)[-1]
        self.assertIn("Campaign: CSR STEM kits", card[0])
        self.assertIn("{why_line}", card[0])                     # the founder sees the real template
        approve = [b for b in card[1] if b.startswith("approve:")][0]
        self.assertIn("Approved", self.say(100, button=approve))

    def test_full_lead_journey(self):
        self.assertIn("Lead added", self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | "
                                                  "Funds STEM labs in Delhi government schools | Priya Sharma"))
        self.assertEqual(self.org.outreach.send_due(datetime.now(timezone.utc)), 0)   # no campaign: nothing sent
        self.approve_campaign()
        lead = next(iter(self.org.outreach.leads.values()))
        self.assertEqual(lead.stage, Stage.QUEUED)

        today = datetime(2026, 12, 2, 5, tzinfo=timezone.utc)
        self.assertEqual(self.org.outreach.send_due(today), 1)
        m = FakeSMTP.sent[0]
        body = m.get_content()
        self.assertEqual(m["To"], "csr@acme.example.org")
        self.assertIn("Hi Priya", body)
        self.assertIn("Acme Foundation funds STEM labs", body)
        self.assertIn(OPT_OUT_LINE, body)
        self.assertEqual(lead.stage, Stage.CONTACTED)

        # Follow-up 1 on day 4, follow-up 2 a week later, then closed.
        self.assertEqual(self.org.outreach.send_due(today + timedelta(days=3)), 0)
        self.assertEqual(self.org.outreach.send_due(today + timedelta(days=4)), 1)
        self.assertTrue(FakeSMTP.sent[-1]["Subject"].startswith("Re: "))
        self.assertEqual(FakeSMTP.sent[-1]["In-Reply-To"], m["Message-ID"])
        self.assertEqual(self.org.outreach.send_due(today + timedelta(days=11)), 1)
        self.assertEqual(self.org.outreach.send_due(today + timedelta(days=21)), 0)
        self.assertEqual(lead.stage, Stage.LOST)
        self.assertEqual(len(FakeSMTP.sent), 3)                  # never more than 2 follow-ups

    def test_reply_goes_to_a_person_with_a_draft(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools | Priya")
        self.approve_campaign()
        self.org.outreach.send_due(datetime.now(timezone.utc))
        FakeIMAP.inbox = [mail("Priya <csr@acme.example.org>", "Re: STEM kits", "Sounds good, can we talk Friday?\n"
                                                                              "\nOn Mon, Team wrote:\n> old")]
        counts = self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        self.assertEqual(counts["lead_replies"], 1)
        lead = next(iter(self.org.outreach.leads.values()))
        self.assertEqual(lead.stage, Stage.REPLIED)
        # Card to people who handle leads: founder and co-manager, not the volunteer.
        for chat in (100, 400):
            card = [c for c in self.cards(chat) if "Your part: Reply to Priya" in c[0]]
            self.assertTrue(card, chat)
        self.assertFalse([c for c in self.cards(300) if "Your part" in c[0]])
        texts = [t for to, t, b in self.tg.sent if to == "400"]
        self.assertTrue(any(t.startswith("Draft reply:") and "[Add a time" in t for t in texts))
        self.assertTrue(any(t.startswith("Their message:") and "Friday" in t and "> old" not in t for t in texts))

        h = self.org.handoffs.active()[0]
        self.assertIn("It's yours", self.say(400, button=f"hclaim:{h.id}"))
        self.assertIn("meera has already taken", self.say(100, button=f"hdone:{h.id}"))
        self.assertIn("marked done", self.say(400, button=f"hdone:{h.id}"))
        self.assertEqual((lead.stage, lead.owner), (Stage.WITH_HUMAN, "meera"))

    def test_no_thanks_is_final(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools")
        self.approve_campaign()
        self.org.outreach.send_due(datetime.now(timezone.utc))
        FakeIMAP.inbox = [mail("csr@acme.example.org", "Re: x", "No thanks, please remove me.")]
        self.org.outreach.read_inbox(datetime.now(timezone.utc))
        lead = next(iter(self.org.outreach.leads.values()))
        self.assertEqual(lead.stage, Stage.OPTED_OUT)
        self.assertIn("csr@acme.example.org", self.org.gate.do_not_contact)
        self.assertEqual(self.org.outreach.send_due(datetime.now(timezone.utc) + timedelta(days=5)), 0)
        self.assertIn("asked not to be contacted",
                      self.say(100, "lead: Acme | csr@acme.example.org | csr | Funds STEM labs again"))

    def test_out_of_office_and_other_mail(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools")
        self.approve_campaign()
        self.org.outreach.send_due(datetime.now(timezone.utc))
        lead = next(iter(self.org.outreach.leads.values()))
        before = lead.next_on
        FakeIMAP.inbox = [mail("csr@acme.example.org", "Automatic reply: away", "I'm away",
                               Auto_Submitted="auto-replied"),
                          mail("Ravi <ravi@school.example.org>", "Workshop for our school?", "Hello, can you visit?")]
        counts = self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        self.assertEqual((counts["auto"], counts["other"]), (1, 1))
        self.assertEqual(lead.next_on, before + timedelta(days=3))
        self.assertTrue(any("not from leads" in t and "Workshop for our school" in t for _, t, _ in self.tg.sent))

    def test_quality_guards(self):
        self.assertIsNone(parse_campaign("SUBJECT: x\nBODY:\nHi {name}\nFOLLOWUP1:\na\nFOLLOWUP2:\nb"))
        self.assertIn("doesn't look right", self.say(100, "lead: Acme | not-an-email | csr | Funds STEM labs"))
        self.assertIn("why they fit", self.say(100, "lead: Acme | a@b.org | csr | ok"))
        self.assertIn("Only people who handle leads", self.say(300, "lead: Acme | a@b.org | csr | Funds labs well"))

    def test_daily_cap(self):
        self.approve_campaign()
        c = next(iter(self.org.outreach.campaigns.values()))
        c.daily_cap = 2
        for i in range(5):
            self.org.outreach.add_lead(f"Org {i}", f"csr{i}@org{i}.example.org", "csr",
                                       "Runs a CSR education programme in Delhi", "test")
        self.assertEqual(self.org.outreach.send_due(datetime.now(timezone.utc)), 2)

    def test_lead_scout_and_restart(self):
        self.org.lead_sources = ["https://directory.example.org/csr"]

        def page(request):
            return httpx.Response(200, text="<p>Acme Foundation, csr@acme.example.org</p>")
        import app.wiring_growth as wg
        original = wg.fetch_text
        wg.fetch_text = lambda url: original(url, httpx.Client(transport=httpx.MockTransport(page)))
        try:
            job = next(j for j in self.org.scheduler.jobs if j.name == "lead_scout")
            job.run(datetime.now(timezone.utc))
        finally:
            wg.fetch_text = original
        self.assertEqual(len(self.org.outreach.leads), 1)
        self.assertTrue(any("Lead scout: 1 new leads" in t for _, t, _ in self.tg.sent))
        self.org.save_state()
        org2 = self.build()
        self.assertEqual(next(iter(org2.outreach.leads.values())).org, "Acme Foundation")


class TestOpportunities(Base):
    def test_find_suggest_prepare_submit(self):
        self.org.opportunities.http = httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, text=PAGE)))
        r = self.say(100, "opportunity: https://awards.example.org/")
        self.assertIn("1 opportunity found", r)                   # the expired one is dropped
        card = [c for c in self.cards(100) if "Opportunity: Young Changemakers Award" in c[0]][0]
        self.assertIn("Deadline: 15 Jan 2027", card[0])
        approve = [b for b in card[1] if b.startswith("approve:")][0]
        self.say(100, button=approve)
        o = next(iter(self.org.opportunities.items.values()))
        self.assertEqual(o.status, OppStatus.PREPARING)
        self.lane_run()
        self.assertEqual(o.status, OppStatus.WITH_PERSON)
        guide = [c for c in self.cards(400) if "Your part: Submit: Young Changemakers Award" in c[0]][0]
        self.assertIn("1. Open the link.", guide[0])
        self.assertIn("By Wed 13 Jan", guide[0])
        texts = [t for to, t, b in self.tg.sent if to == "400"]
        self.assertTrue(any(t.startswith("Describe your project:") for t in texts))
        h = self.org.handoffs.active()[0]
        self.say(400, button=f"hdone:{h.id}")
        self.assertEqual(o.status, OppStatus.SUBMITTED)
        self.assertTrue(any(e.type == "opportunity.submitted" for e in self.org.events.all()))

    def test_cant_with_reason(self):
        self.org.opportunities.http = httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, text=PAGE)))
        self.say(100, "opportunity: https://awards.example.org/")
        card = [c for c in self.cards(100) if "Opportunity:" in c[0]][0]
        self.say(100, button=[b for b in card[1] if b.startswith("approve:")][0])
        self.lane_run()
        h = self.org.handoffs.active()[0]
        self.assertIn("What's in the way", self.say(400, button=f"hcant:{h.id}"))
        self.assertIn("another way", self.say(400, "The form needs a school stamp"))
        self.assertEqual((h.status, h.note), (HandoffStatus.CANT, "The form needs a school stamp"))

    def test_skip_and_expire(self):
        o = self.org.opportunities.add({"name": "X", "url": "https://x.example.org", "deadline": "2027-01-01",
                                        "fit": 8}, "test", date(2026, 12, 1))
        self.org.opportunities.suggest(o)
        self.org.desk.handle_button("dhruva", f"reject:{o.request_id}")
        self.assertEqual(o.status, OppStatus.SKIPPED)
        o2 = self.org.opportunities.add({"name": "Y", "url": "https://y.example.org", "deadline": "2026-12-05"},
                                        "test", date(2026, 12, 1))
        self.assertEqual(self.org.opportunities.expire(date(2026, 12, 6)), 1)
        self.assertEqual(o2.status, OppStatus.EXPIRED)

    def test_registration_warning(self):
        o = self.org.opportunities.add({"name": "CSR grant", "url": "https://g.example.org",
                                        "needs_registration": True}, "test", date(2026, 12, 1))
        self.assertIn("needs a registered organisation", o.card(False))


class TestHandoffNudges(Base):
    def test_jobs_command_and_nudges(self):
        from app.workflows.handoffs import Handoff
        h, people = self.org.handoffs.create(Handoff("Open the LinkedIn page", "Prepared by the AOS.",
                                                     ["Open the link", "Paste the text"], "accounts.open",
                                                     "pipeline:linkedin"))
        self.assertEqual(sorted(people), ["asha", "dhruva", "meera"])
        self.assertIn("1 job(s) for you", self.say(200, "jobs"))
        later = datetime.now(timezone.utc) + timedelta(days=2)
        self.assertEqual(len(self.org.handoffs.due_nudges(later)), 1)
        next(j for j in self.org.scheduler.jobs if j.name == "handoff_nudges").run(later)
        self.assertTrue(any(t.startswith("Reminder. Your part: Open the LinkedIn page") for _, t, _ in self.tg.sent))
        self.assertEqual(self.say(300, "jobs"), "Nothing waiting for you.")


class TestEmailParts(unittest.TestCase):
    def test_parse_trims_quotes_and_flags_bounces(self):
        e = parse_email(mail("x@y.org", "Re: hi", "Yes please.\n\n> earlier"))
        self.assertEqual((e.body, e.auto), ("Yes please.", False))
        b = parse_email(mail("MAILER-DAEMON@google.com", "Delivery Status Notification (Failure)", "gone"))
        self.assertTrue(b.bounce)

    def test_unconfigured(self):
        with self.assertRaises(EmailError):
            from app.channels.email import OutboundEmail
            SmtpSender("", "").send(OutboundEmail("a@b.org", "s", "b"))
        self.assertEqual(ImapReader("", "").fetch_unseen(), [])

    def test_wrong_password_hides_secret(self):
        from app.channels.email import OutboundEmail
        s = SmtpSender("a@b.org", "wrong-secret", smtp_factory=FakeSMTP)
        with self.assertRaises(EmailError) as ctx:
            s.send(OutboundEmail("c@d.org", "s", "b"))
        self.assertNotIn("wrong-secret", str(ctx.exception))


class TestLeadOutcomes(Base):
    def test_won_lost_and_notes(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools")
        self.say(100, "lead: Beta Trust | hi@beta.example.org | foundation | Supports maker education in NCR")
        self.assertIn("Only people who handle leads", self.say(300, "won: Acme"))
        self.assertIn("couldn't find", self.say(100, "won: Gamma"))
        self.assertIn("Noted on Acme Foundation", self.say(100, "lead note: acme | wants a call in January"))
        self.assertIn("recorded as won", self.say(100, "won: Acme | sponsoring 10 Arduino kits"))
        self.assertIn("marked as lost", self.say(400, "lost: Beta"))
        from app.wiring_growth import org_context
        self.assertIn("Acme Foundation (csr) agreed to work with Anantam: sponsoring 10 Arduino kits",
                      org_context(self.org))
        self.assertEqual(self.org.outreach.pipeline_counts()["won"], 1)


if __name__ == "__main__":
    unittest.main()
