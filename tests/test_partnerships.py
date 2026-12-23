"""Partnerships as its own department: its pitch, the brief before a conversation, the register and check-ins."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.growth import Mandate
from app.departments.outreach import Stage
from app.wiring import build_org
from app.wiring_brain import org_status
from app.wiring_growth import org_context
from tests.test_developer import ENV
from tests.test_e2e_loop import FakeSender

BRIEF = """WHO THEY ARE: A sample school with a maker room.
WHY WORK TOGETHER: They have space; we have mentors.
WE COULD OFFER: Mentors.
WE COULD ASK FOR: Their maker room.
QUESTIONS FOR THEM: Who runs the maker room?
FOR YOU TO DECIDE: What a first step looks like."""


class TestPartnerships(unittest.TestCase):
    def setUp(self):
        self.env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = self.build()

    def build(self):
        self.tg = FakeSender()
        return build_org(Settings(), env=self.env, senders={"telegram": self.tg})

    def say(self, text, who="100"):
        reply = self.org.dispatcher.handle(InboundMessage("telegram", who, text=text))
        self.org.deliver()
        return reply or ""

    def lead(self, name="Sample School", kind="school", source="https://school.example/about"):
        lead, why = self.org.outreach.add_lead(name, f"hello@{name.split()[0].lower()}{kind}.example.org", kind,
                                               "Runs a maker room for its students", source, "Meera Rao")
        self.assertIsNotNone(lead, why)
        return lead

    def queued(self, kind):
        return [j for j in self.org.lane.queued() if j.kind == kind]

    def test_its_pitch_is_not_a_request_for_money(self):
        self.say("campaign: Makers | school | 5 schools open to working together")
        self.say("campaign: Donors | csr | 3 CSR calls")
        school, csr = self.queued("outreach.campaign")
        self.assertIn("not a request for money", school.instructions)
        self.assertNotIn("PARTNERSHIP", csr.instructions)
        # A mandate decides the department, whatever the audience usually means.
        m = Mandate("partnerships", "csr", "2 companies to work with", 10)
        self.org.propose_mandate(m)
        self.org.dispatcher.handle(InboundMessage("telegram", "100", button_reply=f"approve:{m.request_id}"))
        self.assertIn("not a request for money", self.queued("outreach.campaign")[-1].instructions)

    def test_a_changed_pitch_keeps_the_departments_rules_after_a_restart(self):
        self.say("campaign: Makers | school | 5 schools")
        self.org.save_state()
        self.org = self.build()
        camp = next(iter(self.org.outreach.campaigns.values()))
        self.assertEqual(camp.department, "partnerships")
        self.assertIn("not a request for money", self.org.outreach.instructions_for(camp))

    def test_a_meeting_brings_a_brief_to_the_founder_only(self):
        lead = self.lead()
        lead.touches.append({"on": "2026-12-01", "kind": "reply", "note": "PRIVATE words from their email"})
        self.say("meeting: Sample School | Thu 4pm")
        job = self.queued("partnerships.brief")[0]
        self.assertNotIn("PRIVATE", job.context)
        self.assertNotIn(lead.email, job.context)
        self.assertIn("No dates, session plans or money", job.instructions)
        self.assertIn("already being written", self.say("partner brief: Sample School"))
        self.org.lane.complete(job.id, BRIEF)
        self.org.deliver()
        got = [to for to, t, _ in self.tg.sent if "Your brief for Sample School" in t]
        self.assertEqual(got, ["100"])

    def test_other_departments_leads_get_no_brief_or_partner(self):
        self.lead("Sample Fund", "foundation")
        self.say("meeting: Sample Fund | Thu 4pm")
        self.say("won: Sample Fund | a small grant")
        self.assertEqual(self.queued("partnerships.brief"), [])
        self.assertEqual(self.org.partnerships.partners, {})

    def test_an_email_subject_never_reaches_the_brief(self):
        lead = self.lead(source="inbox")
        lead.why_fit = "They wrote to us first: SECRET subject"
        self.say("partner brief: Sample School")
        self.assertNotIn("SECRET", self.queued("partnerships.brief")[0].context)

    def test_an_unusable_brief_is_logged_not_sent(self):
        self.lead()
        self.say("partner brief: Sample School")
        self.org.lane.complete(self.queued("partnerships.brief")[0].id, "Sorry, I can't.")
        self.org.deliver()
        self.assertFalse(any("Your brief" in t for _, t, _ in self.tg.sent))
        self.assertIn("WHO THEY ARE", self.org.partnerships.errors[-1])

    def test_won_lead_becomes_a_partner_and_survives_a_restart(self):
        lead = self.lead()
        self.say("won: Sample School | their maker room on Saturdays")
        self.assertIs(lead.stage, Stage.WON)
        self.org.save_state()
        self.org = self.build()
        self.assertIn("Sample School (school): their maker room on Saturdays", self.say("partners"))
        self.assertIn("Partners: Sample School", org_status(self.org, "dhruva"))

    def test_register_by_hand_and_ending_it(self):
        self.assertIn("Only people who manage", self.say("partner: Sample Labs | institute", who="300"))
        self.assertIn("Format", self.say("partner: Sample Labs"))
        self.assertIn("Recorded", self.say("partner: Sample Labs | institute | lab access | Ira Sen"))
        self.assertIn("Sample Labs", org_context(self.org))
        self.say("partner: Sample Labs | institute | lab access twice a month")       # an update, not a second one
        self.assertEqual(len(self.org.partnerships.partners), 1)
        self.assertEqual(org_context(self.org).count("agreed to work with"), 1)
        self.assertIn("Noted", self.say("partner note: Sample | they like the plan"))
        self.assertIn("ended", self.say("partner ended: Sample Labs"))
        self.assertNotIn("Sample Labs", org_context(self.org))                          # pitches stop naming them
        self.say("partner active: Sample Labs")
        self.assertIn("Sample Labs", org_context(self.org))

    def test_quiet_partners_become_a_check_in_job(self):
        dept, today = self.org.partnerships, date(2026, 12, 20)
        for i, days in enumerate((45, 60, 90, 10)):
            dept.add(f"Partner {i}", "school", today - timedelta(days=days), agreed="a room")
        self.assertEqual(dept.check_ins(today), 2)                                      # a couple a day
        jobs = [h for h in self.org.handoffs.active() if h.source.startswith("partner:")]
        self.assertEqual([h.title for h in jobs], ["Check in with Partner 2", "Check in with Partner 1"])
        self.assertEqual(jobs[0].needs, "partners.manage")
        self.assertIn("Team Anantam", jobs[0].copy[0][1])
        self.assertEqual(dept.check_ins(today), 1)
        self.assertEqual(dept.check_ins(today + timedelta(days=1)), 0)                  # not asked again for a month
        self.org.dispatcher.handle(InboundMessage("telegram", "100", button_reply=f"hdone:{jobs[0].id}"))
        self.assertEqual(dept.find("Partner 2").last_contact, datetime.now(
            timezone(timedelta(hours=5, minutes=30))).date().isoformat())


if __name__ == "__main__":
    unittest.main()
