"""The growth engine: mandates approved once, leads at volume, ramped sending, positioning, bulk opportunities."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.growth import capacity, parse_leads, parse_mandates
from app.departments.outreach import Stage
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender
from tests.test_growth import CAMPAIGN, FakeSMTP

REVIEW = """DEPARTMENT: sponsorship
AUDIENCE: csr
DAILY: 100
GOAL: 5 CSR conversations in 30 days
WHY: No sponsorship pipeline yet; CSR budgets for education are large in Delhi NCR.
---
DEPARTMENT: grants
AUDIENCE: foundation
DAILY: 40
GOAL: 3 grant conversations
WHY: Foundations fund youth STEM.
---"""


def leads_reply(n, start=0):
    return "\n".join(f"LEAD: Company {i} Ltd | csr{i}@company{i}.example.com | csr | Runs an education CSR programme "
                     f"in Delhi | https://company{i}.example.com/csr" for i in range(start, start + n))


class Base(unittest.TestCase):
    def setUp(self):
        FakeSMTP.sent = []
        self.env = dict(ENV, EMAIL_REVIEW="campaign", AOS_NO_ROUTER="1",
                        AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), OUTREACH_EMAIL="o@anantam.example",
                        OUTREACH_APP_PASSWORD="app-pass")
        self.tg = FakeSender()
        self.org = self.build()

    def build(self):
        org = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        org.outreach.smtp.smtp_factory = FakeSMTP
        return org

    def lane(self, kind, answer):
        job = self.org.lane.claim_next(lambda j: j.kind == kind)   # lead research may be queued alongside
        self.assertIsNotNone(job, kind)
        self.org.lane.complete(job.id, answer)
        self.org.deliver()
        return job

    def tap(self, button, chat="100"):
        r = self.org.dispatcher.handle(InboundMessage("telegram", chat, button_reply=button))
        self.org.deliver()
        return r

    def approve(self, req_id):
        return self.tap(f"approve:{req_id}")


class TestEngine(Base):
    def run_to_active(self):
        self.org.growth_review(datetime.now(timezone.utc))
        self.lane("growth.review", REVIEW)
        cards = [m for m in self.org.mandates.values() if m.status == "proposed"]
        self.assertEqual(len(cards), 2)
        spons = [m for m in cards if m.department == "sponsorship"][0]
        req = self.org.desk.requests[spons.request_id]
        self.assertIn("can I email up to 100 CSR teams a day for 30 days", req.draft)
        self.assertIn("mission only", req.draft)                       # programme not final yet
        self.assertEqual(req.needs, "decisions.founder")
        self.assertIn("can't approve", self.tap(f"approve:{spons.request_id}", chat="200"))
        self.approve(spons.request_id)
        self.assertEqual(spons.status, "active")
        self.assertTrue(any(j.kind == "growth.leads" and spons.id in j.context for j in self.org.lane.queued()),
                        "lead research starts as soon as the mandate is approved")
        job = self.lane("outreach.campaign", CAMPAIGN)
        self.assertIn("pitch the mission only", job.context)
        self.assertIn("Do NOT describe specific programme content", job.context)
        camp = self.org.outreach.campaigns[spons.campaign_id]
        self.assertIn("volume set by its growth mandate", self.org.desk.requests[camp.request_id].draft)
        self.approve(camp.request_id)
        return spons, camp

    def test_mandate_to_volume_with_warmup(self):
        spons, camp = self.run_to_active()
        day0 = datetime(2026, 12, 3, 5, 30, tzinfo=timezone.utc)
        self.org.growth_daily(day0)
        job = self.lane("growth.leads", leads_reply(60))
        self.assertIn("NEVER guess or construct an email address", job.instructions)
        self.assertEqual(sum(ld.stage is Stage.QUEUED for ld in self.org.outreach.leads.values()), 60)
        self.org.growth_daily(day0)
        self.assertEqual(len(FakeSMTP.sent), 20)                         # warm-up: 20 on day one
        self.org.growth_daily(day0 + timedelta(days=1))
        self.assertEqual(len(FakeSMTP.sent), 20 + 30)                    # 30 on day two
        f = self.org.mandate_funnel(spons)
        self.assertEqual((f["leads"], f["sent"]), (60, 50))
        self.assertIn("sponsorship → csr, 100/day (active)", self.org.dispatcher.handle(
            InboundMessage("telegram", "100", text="growth")))

    def test_direction_change_rewrites_pitch(self):
        spons, camp = self.run_to_active()
        self.org.outreach.add_lead("Acme", "csr@acme.example.org", "csr", "Funds education CSR in Delhi", "t")
        self.org.dispatcher.handle(InboundMessage("telegram", "100", text="programme: A six-week Arduino "
                                                                             "racing-car challenge for grades 6-10"))
        self.org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
        self.org.deliver()
        self.assertEqual(self.org.growth_stage(), "defined")
        self.assertTrue(any("rewriting every active pitch" in t for _, t, _ in self.tg.sent))
        job = self.lane("outreach.campaign", CAMPAIGN.replace("STEM kits", "Arduino racing kits"))
        self.assertIn("POSITIONING (programme defined)", job.context)
        self.assertIn("Arduino racing-car challenge", job.context)
        new = self.org.outreach.campaigns[spons.campaign_id]
        self.assertNotEqual(new.id, camp.id)
        self.approve(new.request_id)
        self.assertEqual(self.org.outreach.by_email("csr@acme.example.org").campaign_id, new.id)
        self.assertEqual(camp.daily_cap, 0)                               # old pitch only finishes follow-ups

    def test_one_open_proposal_per_department_and_restart(self):
        self.org.growth_review(datetime.now(timezone.utc))
        self.lane("growth.review", REVIEW)
        self.org.growth_review(datetime.now(timezone.utc))
        self.lane("growth.review", REVIEW)
        self.assertEqual(len([m for m in self.org.mandates.values() if m.status == "proposed"]), 2)
        self.org.save_state()
        org2 = self.build()
        self.assertEqual(len(org2.mandates), 2)

    def test_pause_and_meeting(self):
        spons, camp = self.run_to_active()
        say = lambda t: self.org.dispatcher.handle(InboundMessage("telegram", "100", text=t))  # noqa: E731
        self.assertIn("Sponsorship paused", say("pause mandate sponsorship"))
        self.assertEqual(spons.status, "paused")
        self.org.outreach.add_lead("Acme Foundation", "csr@acme.example.org", "csr", "Funds STEM in Delhi", "t")
        r = say("meeting: acme | tomorrow at 4pm")
        self.assertIn("Meeting with Acme Foundation recorded", r)
        self.assertIn("remind you 2 hours before", r)
        self.assertEqual(self.org.outreach.by_email("csr@acme.example.org").stage, Stage.MEETING)
        self.assertIn("Calendar invite sent", r)
        invite = [m for m in self.org.outbox.messages if any(str(p).endswith(".ics") for p in m.media)]
        self.assertEqual(len(invite), 1)
        with open(invite[0].media[0], encoding="utf-8", newline="") as fh:
            body = fh.read()
        self.assertIn("SUMMARY:Meeting: Anantam x Acme Foundation", body)
        self.assertIn("TRIGGER:-PT30M", body)
        self.assertTrue(all(len(line.encode()) <= 75 for line in body.split(chr(13) + chr(10))))


class TestBulkOpportunities(Base):
    def test_one_question_for_many(self):
        for i in range(5):
            self.org.opportunities.add({"name": f"Award {i}", "url": f"https://a{i}.example.org", "fit": 8,
                                        "deadline": "2027-02-01"}, "t", date(2026, 12, 1))
        self.org.bulk_opportunities(datetime.now(timezone.utc))
        req = [r for r in self.org.desk.pending() if r.action.kind == "mandate"][0]
        self.assertIn("I found 5 opportunities", req.draft)
        self.approve(req.id)
        packs = [j for j in self.org.lane.jobs.values() if j.kind == "opportunity.pack"]
        self.assertEqual(len(packs), 5)


class TestHelpers(unittest.TestCase):
    def test_capacity_ramp(self):
        d = date(2026, 12, 1)
        self.assertEqual(capacity(1, None, d), 20)
        self.assertEqual(capacity(1, d, d + timedelta(days=3)), 50)
        self.assertEqual(capacity(3, d, d + timedelta(days=30)), 300)

    def test_parsers(self):
        self.assertEqual(len(parse_mandates(REVIEW)), 2)
        self.assertEqual(parse_mandates("DEPARTMENT: rockets\nAUDIENCE: csr\nDAILY: 5\nGOAL: x\nWHY: y"), [])
        leads = parse_leads(leads_reply(2) + "\nLEAD: Bad | not-an-email | csr | x | https://x")
        self.assertEqual(len(leads), 2)


class TestStartersAndPool(Base):
    def test_starter_proposals_once(self):
        self.assertEqual(self.org.growth_starters(), 4)
        self.assertEqual(self.org.growth_starters(), 0)
        depts = sorted(m.department for m in self.org.mandates.values())
        self.assertEqual(depts, ["grants", "partnerships", "pr", "sponsorship"])
        spons = [m for m in self.org.mandates.values() if m.department == "sponsorship"][0]
        self.approve(spons.request_id)
        body = self.org.founder_report(datetime.now(timezone.utc))
        self.assertIn("sponsorship → csr (active, up to 100/day)", body)

    def test_mailbox_pool_rotation_and_threads(self):
        from app.channels.email import MailboxPool, OutboundEmail, SmtpSender
        from app.departments.growth import capacity as ramp
        boxes = [SmtpSender(f"box{i}@anantam.example", "app-pass", smtp_factory=FakeSMTP) for i in range(3)]
        pool = MailboxPool(boxes, [], lambda first, today: ramp(1, first, today))
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        self.assertEqual(pool.capacity(today), 60)                       # 3 new mailboxes x 20
        for i in range(60):
            pool.send(OutboundEmail(f"x{i}@a.example.org", "s", "b"))
        senders = [m["From"] for m in FakeSMTP.sent]
        self.assertEqual({s.split("<")[1].rstrip(">") for s in senders},
                         {"box0@anantam.example", "box1@anantam.example", "box2@anantam.example"})
        from app.channels.email import EmailError
        with self.assertRaises(EmailError):
            pool.send(OutboundEmail("y@a.example.org", "s", "b"))         # all full today
        pool.send(OutboundEmail("x0@a.example.org", "Re: s", "b"), prefer="box1@anantam.example")
        self.assertIn("box1@anantam.example", FakeSMTP.sent[-1]["From"])  # follow-up stays in its thread


class TestDomainMail(unittest.TestCase):
    def test_provider_servers_from_settings(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   OUTREACH_EMAIL="hello@anantam.example", OUTREACH_APP_PASSWORD="p",
                   OUTREACH_SMTP_HOST="smtp.zoho.in", OUTREACH_IMAP_HOST="imap.zoho.in",
                   OUTREACH_MAILBOXES="team@anantam.example:p2")
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        pool = org.outreach.smtp
        self.assertEqual({s.host for s in pool.senders}, {"smtp.zoho.in"})
        self.assertEqual([s.user for s in pool.senders], ["hello@anantam.example", "team@anantam.example"])


if __name__ == "__main__":
    unittest.main()


class TestRenewal(Base):
    """Graduated autonomy for mandates: healthy ones renew themselves, at most twice, after a heads-up."""

    def mandate(self, start):
        from app.departments.growth import Mandate
        m = Mandate("sponsorship", "csr", "5 CSR conversations", 100, status="active", approved_at=start)
        self.org.mandates[m.id] = m
        return m

    def texts(self):
        return [t for _, t, _ in self.tg.sent]

    def test_heads_up_then_renews_twice_then_asks(self):
        start = datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc)
        m = self.mandate(start)
        self.org.growth_daily(start + timedelta(days=29))
        self.assertTrue(any("unless you tap Stop" in t for t in self.texts()))
        self.assertIn(f"norenew:{m.id}", [b for _, _, bs in self.tg.sent for b in bs])
        self.org.growth_daily(start + timedelta(days=31))
        self.assertEqual((m.status, m.renewals), ("active", 1))
        self.assertTrue(any("Renewed the sponsorship" in t for t in self.texts()))
        self.org.growth_daily(m.approved_at + timedelta(days=31))
        self.assertEqual(m.renewals, 2)
        self.org.growth_daily(m.approved_at + timedelta(days=31))
        self.assertEqual(m.status, "done")
        self.assertTrue(any("you decide this one" in t for t in self.texts()))

    def test_dont_renew_button(self):
        start = datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc)
        m = self.mandate(start)
        self.assertIn("Only the founder", self.tap(f"norenew:{m.id}", chat="300"))
        self.assertIn("won't renew", self.tap(f"norenew:{m.id}"))
        self.org.growth_daily(start + timedelta(days=31))
        self.assertEqual(m.status, "done")
        self.assertTrue(any("you asked me not to renew" in t for t in self.texts()))

    def test_unhealthy_does_not_renew(self):
        from app.departments.growth import renewal_check
        self.assertFalse(renewal_check({"sent": 400, "replied": 2, "opted_out": 0}, 0)[0])
        self.assertFalse(renewal_check({"sent": 100, "replied": 5, "opted_out": 3}, 0)[0])
        self.assertTrue(renewal_check({"sent": 400, "replied": 6, "opted_out": 2}, 0)[0])
        self.assertTrue(renewal_check({"sent": 50, "replied": 0, "opted_out": 0}, 1)[0])
        self.assertFalse(renewal_check({"sent": 50, "replied": 9, "opted_out": 0}, 2)[0])


class TestOneMorningSend(unittest.TestCase):
    """Emails go out from one scheduled step each morning, not two."""

    def test_only_one_scheduled_job_sends_email(self):
        from unittest import mock

        from app.departments.outreach import Outreach
        calls = []
        env = dict(ENV, EMAIL_REVIEW="campaign", AOS_NO_ROUTER="1",
                   AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), OUTREACH_EMAIL="o@anantam.example",
                   OUTREACH_APP_PASSWORD="app-pass")
        with mock.patch.object(Outreach, "send_due", lambda self, now: calls.append(now) or 0):
            org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
            senders = []
            for job in org.scheduler.jobs:
                if job.every is not None:
                    continue
                before = len(calls)
                try:
                    job.run(datetime(2026, 12, 3, 5, 30, tzinfo=timezone.utc))
                except Exception:  # noqa: S112 - only which jobs send matters here
                    continue
                if len(calls) > before:
                    senders.append(job.name)
        self.assertEqual(senders, ["growth_daily"])

    def test_a_failed_plan_still_sends_once(self):
        from unittest import mock

        from app.departments.outreach import Outreach
        calls = []
        env = dict(ENV, EMAIL_REVIEW="campaign", AOS_NO_ROUTER="1",
                   AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        with mock.patch.object(Outreach, "send_due", lambda self, now: calls.append(now) or 0):
            org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
            org.outreach.smtp.capacity = mock.Mock(side_effect=RuntimeError("boom"))
            org.growth_daily(datetime(2026, 12, 3, 5, 30, tzinfo=timezone.utc))
        self.assertEqual(len(calls), 1)
        self.assertTrue(any("growth plan: RuntimeError" in e for e in org.outreach.errors))
