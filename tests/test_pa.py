import unittest
from datetime import date, datetime, timezone

from app.core.events import EventLog
from app.core.facts import FactStore, Status
from app.intake.submissions import Submission, receive
from app.pa.brief import BriefData, compose
from app.pa.reminders import Activity, ActivityStatus, due_reminders, handle_reply
from app.pa.speech_acts import Act, classify


class SpeechActTests(unittest.TestCase):
    def test_brainstorm_is_not_a_programme(self):
        c = classify("I'm thinking we could do workshops in government schools")
        self.assertEqual(c.act, Act.BRAINSTORM)

    def test_lets_is_only_a_proposal(self):
        self.assertEqual(classify("Let's run a pilot in January").act, Act.PROPOSAL)

    def test_decision_needs_marker_and_readback(self):
        c = classify("Decided: pilot in January, budget 5000")
        self.assertEqual(c.act, Act.DECISION)
        self.assertTrue(c.needs_readback)

    def test_commitment_needs_readback(self):
        c = classify("Tell School X we'll come on 5 January")
        self.assertEqual(c.act, Act.COMMITMENT)
        self.assertTrue(c.needs_readback)

    def test_hinglish_report(self):
        self.assertEqual(classify("session ho gaya, photos bhej raha hoon").act, Act.REPORT)

    def test_question(self):
        self.assertEqual(classify("How many schools have replied?").act, Act.QUESTION)

    def test_exploration(self):
        self.assertEqual(classify("Look into whether that's realistic").act, Act.EXPLORATION)

    def test_boundary_flagged(self):
        self.assertTrue(classify("Plan the workshop for me").crosses_boundary)
        self.assertTrue(classify("When should I run the next session?").crosses_boundary)

    def test_ambiguous_defaults_downward(self):
        # The weakest act: a conversational reply, nothing filed, started or decided (ADR-0029).
        c = classify("robotics kits for NGO schools")
        self.assertEqual(c.act, Act.STATEMENT)
        self.assertFalse(c.needs_readback)


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.a = Activity("CAD session at School X", date(2026, 12, 9))

    def test_due_after_date_only(self):
        self.assertEqual(due_reminders([self.a], date(2026, 12, 9)), [])
        self.assertEqual(due_reminders([self.a], date(2026, 12, 10)), [self.a])

    def test_cancelled_stops_reminders(self):
        msg = handle_reply(self.a, "cancel ho gaya", date(2026, 12, 10))
        self.assertEqual(self.a.status, ActivityStatus.CANCELLED)
        self.assertIn("cancelled", msg)
        self.assertEqual(due_reminders([self.a], date(2026, 12, 11)), [])

    def test_postponed_moves_date(self):
        handle_reply(self.a, "postponed to 15/12", date(2026, 12, 10))
        self.assertEqual(self.a.on, date(2026, 12, 15))
        self.assertEqual(self.a.status, ActivityStatus.POSTPONED)

    def test_at_most_two_reminders(self):
        self.a.reminders_sent = 2
        self.assertEqual(due_reminders([self.a], date(2026, 12, 12)), [])


class IntakeTests(unittest.TestCase):
    def test_submission_creates_asserted_approximate_count(self):
        facts, events, acts = FactStore(), EventLog(), []
        sub = Submission("founder", "We did the CAD workshop today, about 30 kids, they loved it",
                         media=[b"photo1", b"photo2"],
                         received_at=datetime(2026, 12, 9, 12, tzinfo=timezone.utc))
        res = receive(sub, acts, facts, events)
        count = [f for f in res.facts if f.kind == "participant_count"][0]
        self.assertEqual(count.value, 30)
        self.assertTrue(count.approximate)
        self.assertEqual(count.status, Status.ASSERTED)
        self.assertIn("guardian consent", res.confirmation_prompt)
        self.assertEqual(acts[0].status, ActivityStatus.HELD)
        self.assertEqual(events.all()[0].type, "activity.submitted")

    def test_links_to_expected_activity(self):
        facts, events = FactStore(), EventLog()
        expected = Activity("Arduino session", date(2026, 12, 9))
        acts = [expected]
        receive(Submission("founder", "done, 25 students",
                           received_at=datetime(2026, 12, 9, 15, tzinfo=timezone.utc)), acts, facts, events)
        self.assertEqual(len(acts), 1)
        self.assertEqual(expected.status, ActivityStatus.HELD)


class BriefTests(unittest.TestCase):
    def test_template_brief_without_model(self):
        text = compose(BriefData(day=date(2026, 12, 10), decisions=["Approve 3 posts"], queued_jobs=4),
                       model_available=False)
        self.assertIn("Approve 3 posts", text)
        self.assertIn("Template brief", text)
        self.assertIn("4 AI jobs used a fallback", text)


class TestTwoSessionsOneDay(unittest.TestCase):
    def test_second_report_same_day_is_a_new_session(self):
        import os
        import tempfile

        from app.channels.model import InboundMessage
        from app.config import Settings
        from app.wiring import build_org
        from tests.test_e2e_loop import ENV, FakeSender
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        d = org.dispatcher
        d.handle(InboundMessage("telegram", "100", text="morning session done at school A, 24 students"))
        d.handle(InboundMessage("telegram", "100", text="yes"))
        r = d.handle(InboundMessage("telegram", "100", text="afternoon session done at school B, 30 students"))
        self.assertIn("afternoon session", r)
        d.handle(InboundMessage("telegram", "100", text="yes"))
        self.assertEqual(len(d.activities), 2)
        drafts = [req.draft for req in org.desk.pending()]
        self.assertTrue(any("24 students" in t for t in drafts))
        self.assertTrue(any("30 students" in t for t in drafts))


if __name__ == "__main__":
    unittest.main()
