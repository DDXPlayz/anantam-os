import unittest
from datetime import datetime, timedelta, timezone

from app.access.permissions import AccessControl, AccessError
from app.core.events import EventLog, Event, MAX_CASCADE_DEPTH
from app.core.facts import ClaimLevel, Fact, FactStore, Status, VerificationError


class FactLedgerTests(unittest.TestCase):
    def setUp(self):
        self.store = FactStore()
        self.f = self.store.add(Fact("activity:1", "participant_count", 30, "submission:1", "founder",
                                     claim_level=ClaimLevel.E1, approximate=True))

    def test_new_facts_start_asserted(self):
        self.assertEqual(self.f.status, Status.ASSERTED)

    def test_protected_fact_needs_human(self):
        with self.assertRaises(VerificationError):
            self.store.verify(self.f.id, "model:groq", human=False)

    def test_verify_appends_and_keeps_history(self):
        v = self.store.verify(self.f.id, "founder", human=True)
        self.assertEqual(v.status, Status.VERIFIED)
        self.assertEqual(len(self.store.history("activity:1", "participant_count")), 2)
        self.assertEqual(self.store.current("activity:1", "participant_count").id, v.id)
        self.assertFalse(self.store.is_current(self.f.id))

    def test_correction_supersedes(self):
        c = self.store.correct(self.f.id, 28, "founder")
        self.assertEqual(self.store.current("activity:1", "participant_count").value, 28)
        self.assertEqual(c.supersedes, self.f.id)

    def test_cannot_verify_old_row(self):
        self.store.correct(self.f.id, 28, "founder")
        with self.assertRaises(VerificationError):
            self.store.verify(self.f.id, "founder", human=True)


class EventTests(unittest.TestCase):
    def test_cascade_depth_limit(self):
        log = EventLog()
        seen = []
        log.subscribe("ping", lambda e: seen.append(e) or log.publish(log.child(e, "ping", "echo")))
        log.publish(Event("ping", "test"))
        self.assertEqual(len(seen), MAX_CASCADE_DEPTH)
        self.assertEqual(len(log.dropped_for_depth), 1)


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.ac = AccessControl()
        self.ac.apply_template("founder", "founder", "founder")

    def test_default_deny(self):
        self.assertFalse(self.ac.can("stranger", "posts.view"))

    def test_templates_and_revoke(self):
        self.ac.apply_template("sm", "social_media_lead", "founder")
        self.assertTrue(self.ac.can("sm", "posts.approve_routine"))
        self.assertFalse(self.ac.can("sm", "posts.approve_important"))
        self.ac.revoke_all("sm", "founder")
        self.assertFalse(self.ac.can("sm", "posts.view"))

    def test_delegation_window(self):
        now = datetime.now(timezone.utc)
        self.ac.delegate_all("founder", "co", valid_from=now, valid_to=now + timedelta(days=7))
        self.assertTrue(self.ac.can("co", "decisions.founder", now + timedelta(days=1)))
        self.assertFalse(self.ac.can("co", "decisions.founder", now + timedelta(days=8)))

    def test_non_manager_cannot_grant(self):
        self.ac.apply_template("v", "volunteer", "founder")
        with self.assertRaises(AccessError):
            self.ac.grant("x", "posts.view", "v")

    def test_founder_work_actions_do_not_exist(self):
        for action in ("founder.create_task", "founder.schedule_programme", "founder.set_availability"):
            self.assertFalse(self.ac.can("founder", action))


if __name__ == "__main__":
    unittest.main()
