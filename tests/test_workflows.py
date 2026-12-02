"""Approvals, real senders (against a fake transport), extra routes and the Q6 setting."""
import json
import unittest
from datetime import date

import httpx

from app.access.permissions import AccessControl
from app.channels.model import InboundMessage
from app.channels.senders import Button, SendError, TelegramSender, WhatsAppSender
from app.config import Settings
from app.core.events import AuditLog, EventLog
from app.core.facts import ClaimLevel, Fact, FactStore, Sensitivity
from app.gate.outbound import ConsentRecord, Gate, OutboundAction, Result
from app.pa.dispatcher import Dispatcher
from app.router.adapters import build_router, extra_routes, with_availability
from app.workflows.approvals import ApprovalDesk, ApprovalStatus, card_buttons, card_text

TODAY = date(2026, 12, 2)


def setup_org():
    facts, events, audit, access = FactStore(), EventLog(), AuditLog(), AccessControl()
    access.bootstrap_founder("founder")
    access.apply_template("social", "social_media_lead", "founder")
    access.apply_template("vol", "volunteer", "founder")
    gate = Gate(facts, access, audit, consents={
        "student-a": ConsentRecord("student-a", {"social"}, is_minor=True)})
    desk = ApprovalDesk(gate, access, audit, events)
    return facts, events, audit, access, gate, desk


class TestApprovals(unittest.TestCase):
    def setUp(self):
        self.facts, self.events, self.audit, self.access, self.gate, self.desk = setup_org()

    def test_routine_post_goes_to_everyone_who_can_approve(self):
        out = self.desk.submit(OutboundAction("post", "instagram", tier=1), "Workshop photos!", "ai:social", TODAY)
        self.assertEqual(out.decision.result, Result.HOLD)
        self.assertEqual(out.notify, ["founder", "social"])
        self.assertIn("Routine", card_text(out.request))
        self.assertEqual([b.id.split(":")[0] for b in card_buttons(out.request)], ["approve", "changes", "reject"])

    def test_important_post_only_to_founder(self):
        out = self.desk.submit(OutboundAction("post", "instagram", tier=2), "Big news", "ai:social", TODAY)
        self.assertEqual(out.notify, ["founder"])

    def test_denied_draft_bothers_nobody(self):
        out = self.desk.submit(OutboundAction("post", "instagram", tier=1, unidentified_faces=2),
                               "Group photo", "ai:social", TODAY)
        self.assertEqual(out.decision.result, Result.DENY)
        self.assertIsNone(out.request)
        self.assertEqual(self.desk.pending(), [])

    def test_approve(self):
        r = self.desk.submit(OutboundAction("post", "instagram", tier=1), "x", "ai:social", TODAY).request
        reply = self.desk.handle_button("social", f"approve:{r.id}", TODAY)
        self.assertIn("Approved", reply)
        self.assertEqual((r.status, r.action.approver), (ApprovalStatus.APPROVED, "social"))

    def test_person_without_permission_cannot_approve(self):
        r = self.desk.submit(OutboundAction("post", "instagram", tier=2), "x", "ai:social", TODAY).request
        self.assertIn("can't approve", self.desk.handle_button("social", f"approve:{r.id}", TODAY))
        self.assertIn("can't approve", self.desk.handle_button("vol", f"approve:{r.id}", TODAY))
        self.assertEqual(r.status, ApprovalStatus.PENDING)

    def test_second_tap_reports_who_decided(self):
        r = self.desk.submit(OutboundAction("post", "instagram", tier=1), "x", "ai:social", TODAY).request
        self.desk.handle_button("social", f"reject:{r.id}", TODAY)
        self.assertIn("rejected by social", self.desk.handle_button("founder", f"approve:{r.id}", TODAY))

    def test_gate_rechecked_at_approval_time(self):
        f = self.facts.add(Fact(subject="activity:1", kind="participant_count", value=30, source="s",
                                writer="founder", sensitivity=Sensitivity.INTERNAL, claim_level=ClaimLevel.E1))
        # Unverified fact -> the draft is denied up front.
        out = self.desk.submit(OutboundAction("post", "instagram", tier=1, fact_claims={f.id: ClaimLevel.E1}),
                               "30 students!", "ai:social", TODAY)
        self.assertEqual(out.decision.result, Result.DENY)
        # Verified -> card goes out; then the founder corrects the number before anyone approves.
        v = self.facts.verify(f.id, "founder", human=True)        # append-only: a new row
        r = self.desk.submit(OutboundAction("post", "instagram", tier=1, fact_claims={v.id: ClaimLevel.E1}),
                             "30 students!", "ai:social", TODAY).request
        self.facts.correct(v.id, 28, "founder")
        self.assertIn("can't go out yet", self.desk.handle_button("social", f"approve:{r.id}", TODAY))
        self.assertEqual(r.status, ApprovalStatus.BLOCKED)

    def test_change_then_note(self):
        r = self.desk.submit(OutboundAction("post", "instagram", tier=1), "x", "ai:social", TODAY).request
        self.assertIn("What should change", self.desk.handle_button("founder", f"changes:{r.id}", TODAY))
        self.assertIn("new draft", self.desk.handle_note("founder", "use the Hindi caption"))
        self.assertEqual((r.status, r.note), (ApprovalStatus.CHANGES, "use the Hindi caption"))

    def test_unrelated_button_is_ignored(self):
        self.assertIsNone(self.desk.handle_button("founder", "menu:home"))

    def test_buttons_through_the_pa(self):
        r = self.desk.submit(OutboundAction("post", "instagram", tier=1), "x", "ai:social", TODAY).request
        d = Dispatcher(self.facts, self.events, self.audit, {"telegram:1": "founder"}, desk=self.desk)
        reply = d.handle(InboundMessage("telegram", "1", button_reply=f"changes:{r.id}"))
        self.assertIn("What should change", reply)
        self.assertIn("new draft", d.handle(InboundMessage("telegram", "1", text="shorter please")))


class TestSenders(unittest.TestCase):
    def client(self, seen, status=200):
        def handler(req):
            seen.append(req)
            return httpx.Response(status, json={"ok": True})
        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_telegram_buttons(self):
        seen = []
        TelegramSender("123:abc", client=self.client(seen)).send("42", "Approve?", [Button("approve:1", "Approve")])
        self.assertTrue(str(seen[0].url).endswith("/bot123:abc/sendMessage"))
        body = json.loads(seen[0].content)
        self.assertEqual(body["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "approve:1")

    def test_telegram_error_hides_token(self):
        with self.assertRaises(SendError) as ctx:
            TelegramSender("123:secret", client=self.client([], status=401)).send("42", "hi")
        self.assertNotIn("secret", str(ctx.exception))

    def test_missing_token(self):
        with self.assertRaises(SendError):
            TelegramSender("", client=self.client([])).send("42", "hi")
        with self.assertRaises(SendError):
            WhatsAppSender("", "", client=self.client([])).send("91", "hi")

    def test_whatsapp_buttons_trimmed(self):
        seen = []
        buttons = [Button(f"b:{i}", "A very long button title here") for i in range(5)]
        WhatsAppSender("tok", "555", client=self.client(seen)).send("9199", "Pick one", buttons)
        body = json.loads(seen[0].content)
        btns = body["interactive"]["action"]["buttons"]
        self.assertEqual(len(btns), 3)
        self.assertTrue(all(len(b["reply"]["title"]) <= 20 for b in btns))
        self.assertIn("/555/messages", str(seen[0].url))
        self.assertEqual(seen[0].headers["authorization"], "Bearer tok")

    def test_whatsapp_text(self):
        seen = []
        WhatsAppSender("tok", "555", client=self.client(seen)).send("9199", "hello")
        self.assertEqual(json.loads(seen[0].content)["text"]["body"], "hello")


class TestRoutesAndQ6(unittest.TestCase):
    def test_q6_default_is_yes(self):
        s = Settings()
        self.assertTrue(s.allow_confidential_on_groq)
        self.assertTrue(s.allow_confidential_on_cloudflare)

    def test_extra_routes_are_public_only(self):
        for r in extra_routes():
            self.assertEqual(r.allowed, {Sensitivity.PUBLIC}, r.name)

    def test_routes_without_keys_are_switched_off(self):
        rs = {r.name: r for r in with_availability(extra_routes(), {"CEREBRAS_API_KEY": "k"})}
        self.assertTrue(rs["cerebras-large"].available)
        self.assertFalse(rs["mistral-small"].available)
        self.assertFalse(rs["freellmapi-pool"].available)      # needs a URL as well as a key

    def test_build_router_confidential_reaches_groq_not_pool(self):
        env = {"GROQ_API_KEY": "k", "FREELLMAPI_KEY": "k", "FREELLMAPI_URL": "http://127.0.0.1:3001/v1"}
        seen = []

        def handler(req):
            seen.append(str(req.url))
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        router = build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(handler)),
                              claude_lane_active=False)
        res = router.call("summarise", Sensitivity.CONFIDENTIAL, {"messages": []})
        self.assertEqual(res.route, "groq-large")
        self.assertTrue(all("127.0.0.1" not in u for u in seen))

    def test_pool_used_for_public_when_it_is_the_only_one(self):
        env = {"FREELLMAPI_KEY": "k", "FREELLMAPI_URL": "http://127.0.0.1:3001/v1/"}
        seen = []

        def handler(req):
            seen.append(str(req.url))
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        router = build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(handler)),
                              claude_lane_active=False)
        res = router.call("draft", Sensitivity.PUBLIC, {"messages": []})
        self.assertEqual(res.route, "freellmapi-pool")
        self.assertEqual(seen, ["http://127.0.0.1:3001/v1/chat/completions"])


if __name__ == "__main__":
    unittest.main()
