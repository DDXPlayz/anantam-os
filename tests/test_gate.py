import unittest
from datetime import date

from app.access.permissions import AccessControl
from app.core.events import AuditLog
from app.core.facts import ClaimLevel, Fact, FactStore
from app.gate.outbound import ConsentRecord, Gate, OutboundAction, Result

TODAY = date(2026, 12, 10)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.facts = FactStore()
        raw = self.facts.add(Fact("activity:1", "participant_count", 28, "s:1", "founder",
                                  claim_level=ClaimLevel.E1))
        self.verified = self.facts.verify(raw.id, "founder", human=True)
        self.unverified = self.facts.add(Fact("activity:2", "participant_count", 40, "s:2", "founder",
                                              claim_level=ClaimLevel.E1))
        self.ac = AccessControl()
        self.ac.apply_template("founder", "founder", "founder")
        self.ac.apply_template("sm", "social_media_lead", "founder")
        consents = {
            "kid-a": ConsentRecord("kid-a", {"internal", "website", "social"}, is_minor=True),
            "kid-b": ConsentRecord("kid-b", {"internal", "website"}, is_minor=True),
        }
        self.gate = Gate(self.facts, self.ac, AuditLog(), consents=consents,
                         do_not_contact={"org:spam"}, caps={"post": 2, "email": 50})

    def post(self, **kw):
        base = dict(kind="post", channel="instagram", tier=1, approver="sm",
                    fact_claims={self.verified.id: ClaimLevel.E1})
        base.update(kw)
        return OutboundAction(**base)

    def test_routine_post_with_verified_fact_and_consent_passes(self):
        self.assertTrue(self.gate.check(self.post(people_in_media=["kid-a"]), TODAY).allowed)

    def test_unverified_number_is_denied(self):
        d = self.gate.check(self.post(fact_claims={self.unverified.id: ClaimLevel.E1}), TODAY)
        self.assertEqual(d.result, Result.DENY)

    def test_claim_above_evidence_is_denied(self):
        d = self.gate.check(self.post(fact_claims={self.verified.id: ClaimLevel.E3}), TODAY)
        self.assertEqual(d.result, Result.DENY)

    def test_consent_scope_is_per_platform(self):
        d = self.gate.check(self.post(people_in_media=["kid-b"]), TODAY)      # website-only consent
        self.assertEqual(d.result, Result.DENY)
        d2 = self.gate.check(self.post(channel="website", people_in_media=["kid-b"]), TODAY)
        self.assertTrue(d2.allowed)

    def test_unknown_faces_are_denied(self):
        self.assertEqual(self.gate.check(self.post(unidentified_faces=1), TODAY).result, Result.DENY)

    def test_names_need_permission(self):
        self.assertEqual(self.gate.check(self.post(people_in_media=["kid-a"], names_shown=["kid-a"]),
                                         TODAY).result, Result.DENY)

    def test_generated_media_on_activity_denied(self):
        self.assertEqual(self.gate.check(self.post(generated_media_on_activity=True), TODAY).result,
                         Result.DENY)

    def test_tier2_needs_important_approver(self):
        d = self.gate.check(self.post(tier=2), TODAY)
        self.assertEqual(d.result, Result.HOLD)
        self.assertEqual(d.needs, "posts.approve_important")
        self.assertTrue(self.gate.check(self.post(tier=2, approver="founder"), TODAY).allowed)

    def test_tier1_autonomous_template_needs_no_approver(self):
        self.gate.autonomous_templates.add("session-carousel")
        self.assertTrue(self.gate.check(self.post(approver=None, template="session-carousel"), TODAY).allowed)
        self.assertEqual(self.gate.check(self.post(approver=None, template="new-format"), TODAY).result,
                         Result.HOLD)

    def test_daily_cap(self):
        a = self.post()
        for _ in range(2):
            self.gate.record_sent(a, TODAY)
        self.assertEqual(self.gate.check(a, TODAY).result, Result.HOLD)

    def test_ignore_caps_still_checks_the_rest(self):
        a = self.post()
        for _ in range(2):
            self.gate.record_sent(a, TODAY)
        self.assertTrue(self.gate.check(a, TODAY, ignore_caps=True).allowed)      # a cross-post of a counted post
        self.gate.kill_switches.add("publishing")
        self.assertEqual(self.gate.check(a, TODAY, ignore_caps=True).result, Result.HOLD)

    def test_kill_switch(self):
        self.gate.kill_switches.add("publishing")
        self.assertEqual(self.gate.check(self.post(), TODAY).result, Result.HOLD)

    def test_do_not_contact_and_campaign_approval(self):
        email = OutboundAction(kind="email", channel="email", recipient="org:spam", campaign_id="c1")
        self.assertEqual(self.gate.check(email, TODAY).result, Result.DENY)
        ok = OutboundAction(kind="email", channel="email", recipient="org:school", campaign_id="c1")
        self.assertEqual(self.gate.check(ok, TODAY).result, Result.HOLD)
        self.gate.approved_campaigns.add("c1")
        self.assertTrue(self.gate.check(ok, TODAY).allowed)


if __name__ == "__main__":
    unittest.main()
