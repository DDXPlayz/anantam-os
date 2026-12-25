"""Undo puts back exactly what the person did last, and says so when it can't (ADR-0023)."""
import unittest
from datetime import date, datetime, timedelta, timezone

from app.core.facts import Fact, Sensitivity
from app.departments.outreach import CampaignStatus, Stage
from app.gate.outbound import OutboundAction
from app.identity.assurance import NeedsConfirm, weak
from app.pa.reminders import Activity
from app.workflows.approvals import ApprovalStatus
from app.workflows.handoffs import HandoffStatus
from app.workflows.work import WorkStatus
from tests import test_growth as growth


class Base(growth.Base):
    def setUp(self):
        super().setUp()
        self.me = self.org.dispatcher.team["telegram:100"]

    def undo(self, chat=100):
        return self.say(chat, "undo")

    def undone(self, reply):
        self.assertTrue(reply.startswith("Undone: "), reply)

    def open_reminders(self):
        return [r["what"] for r in self.org.reminders_of(self.me)]


class Personal(Base):
    def test_set_cancel_and_move_a_reminder(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        at = self.org.reminders_of(self.me)[0]["at"]
        self.say(100, "move reminder 1 to 6pm")
        self.undone(self.undo())
        self.assertEqual(self.org.reminders_of(self.me)[0]["at"], at)
        self.say(100, "cancel reminder 1")
        self.assertEqual(self.open_reminders(), [])
        self.undone(self.undo())
        self.assertEqual(self.open_reminders(), ["call Priya"])

    def test_undo_a_new_reminder(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.assertIn("reminder set: call Priya", self.undo())
        self.assertEqual(self.open_reminders(), [])

    def test_cancel_all_comes_back(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.say(100, "remind me to buy tape tomorrow at 6pm")
        self.say(100, "cancel all reminders")
        self.undone(self.undo())
        self.assertEqual(len(self.open_reminders()), 2)

    def test_to_do_list(self):
        self.say(100, "add buy markers to my list")
        self.say(100, "done 1")
        self.undone(self.undo())
        self.assertEqual(len(self.org.todos_of(self.me)), 1)

    def test_something_older_is_named_first_and_needs_a_yes(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.say(100, "status")
        r = self.undo()
        self.assertIn("reminder set: call Priya", r)
        self.assertEqual(self.open_reminders(), ["call Priya"])
        self.undone(self.say(100, "yes"))
        self.assertEqual(self.open_reminders(), [])

    def test_no_leaves_it(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.say(100, "status")
        self.undo()
        self.assertIn("stays", self.say(100, "no"))
        self.assertEqual(self.open_reminders(), ["call Priya"])

    def test_undo_again_goes_one_further_back(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.say(100, "add buy markers to my list")
        self.undone(self.undo())
        self.assertIn("call Priya", self.undo())
        self.undone(self.say(100, "yes"))
        self.assertIn("nothing of yours", self.undo())

    def test_undo_a_named_thing(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.say(100, "add buy markers to my list")
        self.assertIn("call Priya", self.say(100, "undo the reminder"))
        self.undone(self.say(100, "yes"))
        self.assertEqual((self.open_reminders(), len(self.org.todos_of(self.me))), ([], 1))
        self.assertIn("buy markers", self.say(100, "what can you undo"))

    def test_only_your_own_steps(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.assertIn("nothing of yours", self.undo(400))

    def test_changed_since_is_said_and_left_alone(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.org.reminders_of(self.me)[0]["at"] = datetime.now(timezone.utc).isoformat()
        self.assertIn("can't take that back", self.undo())
        self.assertEqual(self.open_reminders(), ["call Priya"])

    def test_survives_a_restart(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.org = self.build()
        self.undone(self.undo())
        self.assertEqual(self.open_reminders(), [])

    def test_a_day_later_there_is_nothing(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.org.undo.clock = lambda: datetime.now(timezone.utc) + timedelta(hours=25)
        self.assertIn("nothing of yours", self.undo())


class Approvals(Base):
    def post(self, channel="instagram"):
        return self.org.desk.submit(OutboundAction("post", channel, tier=2), "A caption for the post",
                                    "ai:social").request

    def test_a_post_handed_to_a_person_is_pulled_back(self):
        r = self.post()
        self.say(100, button=f"approve:{r.id}")
        job = next(h for h in self.org.handoffs.items.values() if h.source == f"post:{r.id}")
        self.assertIn("waiting for approval again", self.undo())
        self.assertIs(r.status, ApprovalStatus.PENDING)
        self.assertFalse(job.active)
        self.assertNotIn(r.id, self.org.publisher.published)
        self.say(100, button=f"approve:{r.id}")                          # and it can be approved again
        self.assertIs(r.status, ApprovalStatus.APPROVED)

    def test_a_post_that_is_up_stays_and_is_said(self):
        r = self.post()
        self.org.publisher.published[r.id] = "ig-123"
        self.say(100, button=f"approve:{r.id}")
        self.assertIn("already posted", self.undo())
        self.assertIs(r.status, ApprovalStatus.APPROVED)

    def test_a_post_a_person_has_put_up_stays(self):
        r = self.post()
        self.say(100, button=f"approve:{r.id}")
        next(h for h in self.org.handoffs.items.values() if h.source == f"post:{r.id}").status = HandoffStatus.DONE
        self.assertIn("can't take that back", self.undo())

    def test_a_rejection(self):
        r = self.post()
        self.say(100, button=f"reject:{r.id}")
        self.undone(self.undo())
        self.assertIs(r.status, ApprovalStatus.PENDING)

    def test_a_pause_holds_the_post_and_undo_lets_go_of_it(self):
        r = self.post()
        self.say(100, "pause posting")
        self.say(100, button=f"approve:{r.id}")
        self.assertIn(r.id, self.org.publisher.held)
        self.undone(self.undo())
        self.assertNotIn(r.id, self.org.publisher.held)

    def campaign(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools | Priya")
        self.say(100, "campaign: CSR STEM kits | csr | 3 CSR calls in December")
        self.lane_run()
        self.say(100, button=[b for b in self.cards(100)[-1][1] if b.startswith("approve:")][0])
        return next(iter(self.org.outreach.campaigns.values())), next(iter(self.org.outreach.leads.values()))

    def test_a_campaign_before_and_after_its_emails(self):
        c, lead = self.campaign()
        self.assertIs(lead.stage, Stage.QUEUED)
        self.undone(self.undo())
        self.assertIs(c.status, CampaignStatus.PENDING)
        self.assertIs(lead.stage, Stage.FOUND)
        self.assertEqual(self.org.outreach.send_due(datetime.now(timezone.utc)), 0)
        self.say(100, button=f"approve:{c.request_id}")
        self.assertEqual(self.org.outreach.send_due(datetime.now(timezone.utc)), 1)
        self.assertIn("1 email(s) had already gone out", self.undo())
        self.assertEqual(self.org.outreach.send_due(datetime.now(timezone.utc) + timedelta(days=5)), 0)

    def test_after_a_face_sign_in_undoing_an_approval_is_free_but_undoing_a_pause_is_not(self):
        r = self.post()
        self.say(100, button=f"approve:{r.id}")
        token = weak.set(True)
        try:
            self.undone(self.undo())
            self.say(100, "pause posting")
            with self.assertRaises(NeedsConfirm):
                self.undo()
            self.assertTrue(self.org.gate.kill_switches)
        finally:
            weak.reset(token)
        self.undone(self.undo())                                         # the same word works once confirmed
        self.assertFalse(self.org.gate.kill_switches)


class Records(Base):
    def test_a_corrected_number(self):
        a = Activity("workshop", date.today())
        self.org.dispatcher.activities.append(a)
        f = self.org.facts.add(Fact(subject=f"activity:{a.id}", kind="participant_count", value=30, source="t",
                                    writer=self.me, sensitivity=Sensitivity.INTERNAL))
        self.org.facts.verify(f.id, by=self.me, human=True)
        self.org.dispatcher.recent_session["telegram:100"] = (a.id, datetime.now(timezone.utc))
        self.say(100, "actually it was 45 students")
        self.undone(self.undo())
        self.assertEqual(int(self.org.facts.current(f"activity:{a.id}", "participant_count").value), 30)

    def test_a_decision_and_a_memory(self):
        self.say(100, "decided: we print the certificates ourselves")
        self.say(100, "yes")
        self.undone(self.undo())
        self.assertFalse([f for f in self.org.facts.history(f"person:{self.me}", "decision")
                          if self.org.facts.is_current(f.id) and f.status.value == "verified"])
        self.say(100, "remember: never use exclamation marks")
        self.undone(self.undo())
        self.assertIn("Nothing yet", self.say(100, "what do you remember"))
        self.say(100, "remember: never use exclamation marks")
        self.say(100, "forget 1")
        self.undone(self.undo())
        self.assertIn("exclamation", self.say(100, "what do you remember"))

    def test_a_session_noted_and_cancelled(self):
        day = date.today() + timedelta(days=9)
        self.say(100, f"workshop at Green School on {day.day}/{day.month}")
        self.say(100, "yes")
        a = self.org.dispatcher.activities[-1]
        self.say(100, "the Green School workshop is cancelled")
        self.assertEqual(a.status.value, "cancelled")
        self.undone(self.undo())
        self.assertEqual((a.status.value, a.on), ("expected", day))

    def test_a_lead_added_and_marked_lost(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools | Priya")
        self.say(100, "lost: Acme")
        lead = next(iter(self.org.outreach.leads.values()))
        self.undone(self.undo())
        self.assertEqual((lead.stage, lead.touches), (Stage.FOUND, []))
        self.undo()
        self.undone(self.say(100, "yes"))
        self.assertFalse(self.org.outreach.leads)
        self.assertFalse(self.build().outreach.leads)

    def test_a_win_is_taken_out_of_what_we_claim(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools | Priya")
        self.say(100, "won: Acme | kits for two schools")
        self.undone(self.undo())
        f = self.org.facts.current("org:Acme Foundation", "partnership")
        self.assertEqual(f.status.value, "retracted")


class Work(Base):
    def test_a_job_passed_on(self):
        self.say(100, "ask Meera to print the posters")
        h = self.org.handoffs.for_person("meera")[0]
        self.undone(self.undo())
        self.assertFalse(h.active)
        self.assertTrue([t for to, t, _ in self.tg.sent if to == "400" and "Not needed after all" in t])

    def test_work_started_and_cancelled(self):
        self.say(100, "critique our pitch")
        w = next(iter(self.org.work.items.values()))
        self.assertTrue(w.open)
        self.say(100, f"cancel {w.id}")
        self.assertIs(w.status, WorkStatus.CANCELLED)
        self.undone(self.undo())
        self.assertTrue(w.open)
        self.undo()
        self.undone(self.say(100, "yes"))
        self.assertIs(w.status, WorkStatus.CANCELLED)

    def test_away_mode(self):
        self.say(100, "I'm away")
        self.assertIn(self.me, self.org.away)
        self.undone(self.undo())
        self.assertNotIn(self.me, self.org.away)

    def test_a_message_that_has_gone_is_not_swapped_for_something_older(self):
        self.say(100, "remind me to call Priya tomorrow at 5pm")
        self.say(100, "message Meera saying the van is here")
        self.assertIn("can't take that back", self.undo())
        self.assertEqual(self.open_reminders(), ["call Priya"])


if __name__ == "__main__":
    unittest.main()
