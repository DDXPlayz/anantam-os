"""Graduated autonomy: a clean track record earns a standing approval, with a heads-up, Stop and take-back."""
import unittest
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalStatus
from app.workflows.autonomy import THRESHOLD, Autonomy
from tests.test_brain import build


def tap(org, button, chat="100"):
    return org.dispatcher.handle(InboundMessage("telegram", chat, button_reply=button))


def say(org, text, chat="100"):
    return org.dispatcher.handle(InboundMessage("telegram", chat, text=text))


def post(org, channel="instagram", tier=1, text="Our robotics club built line followers today."):
    return org.desk.submit(OutboundAction("post", channel, tier=tier), text, "ai:social (test)")


def clean_run(org, n=THRESHOLD, channel="instagram"):
    for _ in range(n):
        out = post(org, channel)
        tap(org, f"approve:{out.request.id}")


def proposal(org):
    return [r for r in org.desk.pending() if r.action.kind == "autonomy"]


class TrackRecord(unittest.TestCase):
    def test_asks_after_a_clean_run_only_once(self):
        org, _ = build()
        clean_run(org, THRESHOLD - 1)
        self.assertEqual(proposal(org), [])
        clean_run(org, 3)
        self.assertEqual(len(proposal(org)), 1)
        self.assertIn("routine Instagram posts", proposal(org)[0].draft)

    def test_a_change_resets_the_streak(self):
        org, _ = build()
        clean_run(org, THRESHOLD - 1)
        out = post(org)
        tap(org, f"changes:{out.request.id}")
        say(org, "shorter please")
        clean_run(org, 1)
        self.assertEqual(proposal(org), [])
        self.assertEqual(org.autonomy.streak["post:instagram"], 1)

    def test_important_posts_never_count(self):
        org, _ = build()
        for _ in range(THRESHOLD + 2):
            out = post(org, tier=2)
            tap(org, f"approve:{out.request.id}")
        self.assertEqual(proposal(org), [])

    def test_declined_waits_for_another_full_run(self):
        a = Autonomy(streak={"post:instagram": THRESHOLD}, declined={"post:instagram": THRESHOLD})
        self.assertFalse(a.ready("post:instagram"))
        a.streak["post:instagram"] = 2 * THRESHOLD
        self.assertTrue(a.ready("post:instagram"))


class Granted(unittest.TestCase):
    def setUp(self):
        self.org, _ = build()
        clean_run(self.org)
        self.reply = tap(self.org, f"approve:{proposal(self.org)[0].id}")
        self.org.outbox.messages.clear()

    def test_grant_recorded(self):
        self.assertIn("heads-up", self.reply)
        self.assertIn("post:instagram", self.org.autonomy.grants)
        self.assertEqual(self.org.autonomy.grants["post:instagram"].granted_by, "dhruva")

    def test_new_post_is_approved_held_and_announced(self):
        out = post(self.org)
        r = out.request
        self.assertIs(r.status, ApprovalStatus.APPROVED)
        self.assertEqual(out.notify, [])
        self.assertNotIn(r.id, self.org.publisher.published)          # waits for the veto window
        at = datetime.fromisoformat(self.org.planner.schedule[r.id])
        self.assertGreater(at, datetime.now(timezone.utc) + timedelta(minutes=100))
        heads = [m for m in self.org.outbox.messages if "Heads-up" in m.text]
        self.assertEqual(len(heads), 1)
        self.assertEqual([b.id for b in heads[0].buttons], [f"veto:{r.id}"])
        self.org.publish_planned(at + timedelta(minutes=1))
        self.assertIn(r.id, self.org.publisher.published)

    def test_planned_post_keeps_its_time(self):
        when = datetime.now(timezone.utc) + timedelta(days=3)
        self.org.planner.upcoming = when
        r = post(self.org).request
        self.org.planner.upcoming = None
        self.assertEqual(datetime.fromisoformat(self.org.planner.schedule[r.id]), when)
        heads = [m.text for m in self.org.outbox.messages if "Heads-up" in m.text][0]
        self.assertIn(when.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%a %H:%M"), heads)

    def test_other_platforms_and_tiers_still_ask(self):
        self.assertIs(post(self.org, "linkedin").request.status, ApprovalStatus.PENDING)
        self.assertIs(post(self.org, tier=2).request.status, ApprovalStatus.PENDING)

    def test_safety_checks_still_apply(self):
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=1, unidentified_faces=2),
                                   "faces", "ai:social (test)")
        self.assertIsNone(out.request)                                # denied by the gate, nothing posted

    def test_stop_before_it_goes_out(self):
        r = post(self.org).request
        reply = tap(self.org, f"veto:{r.id}")
        self.assertIn("Stopped", reply)
        self.assertIs(r.status, ApprovalStatus.REJECTED)
        self.assertNotIn(r.id, self.org.planner.schedule)
        self.org.publish_planned(datetime.now(timezone.utc) + timedelta(days=1))
        self.assertNotIn(r.id, self.org.publisher.published)

    def test_two_stops_end_the_grant(self):
        tap(self.org, f"veto:{post(self.org).request.id}")
        reply = tap(self.org, f"veto:{post(self.org).request.id}")
        self.assertIn("back to asking", reply)
        self.assertNotIn("post:instagram", self.org.autonomy.grants)
        self.assertIs(post(self.org).request.status, ApprovalStatus.PENDING)

    def test_only_founder_can_stop_or_take_back(self):
        self.assertIn("Only the founder", say(self.org, "manual", chat="300"))
        self.assertIn("can't stop", tap(self.org, f"veto:{post(self.org).request.id}", chat="300"))

    def test_manual_takes_it_back_and_summary(self):
        self.assertIn("on my own since", say(self.org, "autonomy"))
        self.assertIn("ask you about every one", say(self.org, "manual"))
        self.assertIs(post(self.org).request.status, ApprovalStatus.PENDING)
        self.assertIn("Everything still comes to you", Autonomy().summary())

    def test_survives_restart(self):
        state = self.org.autonomy.to_dict()
        again = Autonomy.from_dict(state)
        self.assertIn("post:instagram", again.grants)


if __name__ == "__main__":
    unittest.main()


class Dashboard(unittest.TestCase):
    def test_founder_sees_autonomy_and_health(self):
        from types import SimpleNamespace

        from app.dashboard import views
        org, _ = build()
        clean_run(org)
        tap(org, f"approve:{proposal(org)[0].id}")
        state = SimpleNamespace(dispatcher=org.dispatcher, org=org, kill_switches=set())
        page = views.render(views.snapshot(state, "dhruva"), "Anantam", "A.R.T.H.U.R.")
        self.assertIn("On my own", page)
        self.assertIn("routine Instagram posts: on my own since", page)
        self.assertIn("Health", page)
        volunteer = views.render(views.snapshot(state, "ravi"), "Anantam", "A.R.T.H.U.R.")
        self.assertNotIn("On my own", volunteer)
