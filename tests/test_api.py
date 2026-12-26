"""Webhooks, signatures and the PA dispatcher, all offline with synthetic data."""
import hashlib
import hmac
import json
import unittest

from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app, parse_team
from app.channels.model import InboundMessage
from app.core.events import AuditLog, EventLog
from app.core.facts import FactStore, Status
from app.pa.dispatcher import Dispatcher

TG_SECRET = "tg-test-secret"
WA_TOKEN = "wa-verify-test"
WA_APP_SECRET = "wa-app-secret-test"
FOUNDER_WA = "919900000001"


def make_state():
    facts, events, audit = FactStore(), EventLog(), AuditLog()
    team = {"telegram:111": "founder", f"whatsapp:{FOUNDER_WA}": "founder"}
    return AppState(Secrets(TG_SECRET, WA_TOKEN, WA_APP_SECRET), Dispatcher(facts, events, audit, team))


def wa_text(sender, body, mid="wamid.1"):
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {
        "messages": [{"from": sender, "id": mid, "type": "text", "text": {"body": body}}]}}]}]}


def sign(raw: bytes, secret=WA_APP_SECRET):
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


class TestHealth(unittest.TestCase):
    def test_health(self):
        c = TestClient(create_app(make_state()))
        r = c.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True})

    def test_health_fails_when_the_scheduler_stops(self):
        state = make_state()
        state.beat.start(now=-1e6)
        state.beat.tick(now=-1e6)       # long before now on the monotonic clock
        r = TestClient(create_app(state)).get("/health")
        self.assertEqual(r.status_code, 503)
        self.assertFalse(r.json()["ok"])
        self.assertTrue(r.json()["problems"][0].startswith("scheduler:"))


class TestTelegram(unittest.TestCase):
    def setUp(self):
        self.state = make_state()
        self.c = TestClient(create_app(self.state))

    def post(self, update, secret=TG_SECRET):
        h = {"X-Telegram-Bot-Api-Secret-Token": secret} if secret else {}
        return self.c.post("/webhooks/telegram", json=update, headers=h)

    def test_rejects_missing_or_wrong_secret(self):
        upd = {"message": {"message_id": 1, "from": {"id": 111}, "text": "hi"}}
        self.assertEqual(self.post(upd, secret=None).status_code, 403)
        self.assertEqual(self.post(upd, secret="wrong").status_code, 403)
        self.assertEqual(self.state.outbox.messages, [])

    def test_rejects_everything_when_secret_not_configured(self):
        self.state.secrets.telegram_secret = None
        upd = {"message": {"message_id": 1, "from": {"id": 111}, "text": "hi"}}
        self.assertEqual(self.post(upd).status_code, 403)

    def test_founder_message_gets_reply(self):
        r = self.post({"message": {"message_id": 1, "from": {"id": 111},
                                   "text": "maybe we could try a drone workshop?"}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.state.outbox.messages), 1)
        self.assertIn("nothing decided", self.state.outbox.messages[0].text)

    def test_photo_with_caption_goes_to_intake(self):
        self.post({"message": {"message_id": 2, "from": {"id": 111},
                               "caption": "session done, about 30 kids",
                               "photo": [{"file_id": "small"}, {"file_id": "large"}]}})
        reply = self.state.outbox.messages[-1].text
        self.assertIn("Confirm 30 students", reply)
        self.assertIn("consent", reply)
        pending = [e for e in self.state.dispatcher.events.all() if e.type == "media.pending"]
        self.assertEqual(pending[0].payload["ids"], ["large"])


class TestWhatsApp(unittest.TestCase):
    def setUp(self):
        self.state = make_state()
        self.c = TestClient(create_app(self.state))

    def post(self, payload, signature=True, secret=WA_APP_SECRET):
        raw = json.dumps(payload).encode()
        h = {"Content-Type": "application/json"}
        if signature:
            h["X-Hub-Signature-256"] = sign(raw, secret)
        return self.c.post("/webhooks/whatsapp", content=raw, headers=h)

    def test_verify_challenge(self):
        ok = self.c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe",
                                                       "hub.verify_token": WA_TOKEN,
                                                       "hub.challenge": "12345"})
        self.assertEqual((ok.status_code, ok.text), (200, "12345"))
        bad = self.c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe",
                                                        "hub.verify_token": "nope",
                                                        "hub.challenge": "12345"})
        self.assertEqual(bad.status_code, 403)

    def test_signature_required(self):
        self.assertEqual(self.post(wa_text(FOUNDER_WA, "hi"), signature=False).status_code, 403)
        self.assertEqual(self.post(wa_text(FOUNDER_WA, "hi"), secret="other").status_code, 403)
        self.assertEqual(self.state.outbox.messages, [])

    def test_tampered_body_rejected(self):
        raw = json.dumps(wa_text(FOUNDER_WA, "hi")).encode()
        sig = sign(raw)
        tampered = raw.replace(b"hi", b"yo")
        r = self.c.post("/webhooks/whatsapp", content=tampered,
                        headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})
        self.assertEqual(r.status_code, 403)

    def test_unknown_sender_gets_neutral_reply_and_no_action(self):
        self.post(wa_text("919999999999", "we decided to partner with you"))
        self.assertIn("Someone from the team", self.state.outbox.messages[-1].text)
        self.assertEqual(self.state.dispatcher.facts.all(), [])
        self.assertEqual(self.state.dispatcher.audit.entries()[-1].action, "inbound.unknown_sender")

    def test_decision_needs_readback_then_yes(self):
        self.post(wa_text(FOUNDER_WA, "Decided: we go with Robotics Club as the name", "m1"))
        self.assertIn("Reply yes", self.state.outbox.messages[-1].text)
        self.assertEqual(self.state.dispatcher.facts.all(), [])     # nothing recorded yet
        self.post(wa_text(FOUNDER_WA, "haan", "m2"))
        self.assertEqual(self.state.outbox.messages[-1].text, "Recorded as a decision.")
        f = self.state.dispatcher.facts.all()[-1]
        self.assertEqual((f.kind, f.status), ("decision", Status.VERIFIED))

    def test_decision_readback_no(self):
        self.post(wa_text(FOUNDER_WA, "Decided: weekly posts on Monday", "m1"))
        self.post(wa_text(FOUNDER_WA, "no", "m2"))
        self.assertIn("not recorded", self.state.outbox.messages[-1].text)
        self.assertEqual(self.state.dispatcher.facts.all(), [])

    def test_boundary_request_refused_politely(self):
        self.post(wa_text(FOUNDER_WA, "schedule my sessions for next week"))
        self.assertIn("Programme design and scheduling are yours", self.state.outbox.messages[-1].text)

    def test_non_message_events_are_acked(self):
        status_only = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x", "status": "read"}]}}]}]}
        self.assertEqual(self.post(status_only).status_code, 200)
        self.assertEqual(self.state.outbox.messages, [])


class TestParsing(unittest.TestCase):
    def test_parse_team(self):
        self.assertEqual(parse_team("telegram:1=founder, whatsapp:91=co"),
                         {"telegram:1": "founder", "whatsapp:91": "co"})
        self.assertEqual(parse_team(None), {})

    def test_whatsapp_voice_note(self):
        from app.channels.whatsapp import parse_payload
        p = {"entry": [{"changes": [{"value": {"messages": [
            {"from": "1", "id": "a", "type": "audio", "audio": {"id": "media9", "voice": True}}]}}]}]}
        m = parse_payload(p)[0]
        self.assertEqual((m.media_ids, m.media_kinds), (["media9"], ["voice"]))

    def test_whatsapp_button_reply(self):
        from app.channels.whatsapp import parse_payload
        p = {"entry": [{"changes": [{"value": {"messages": [
            {"from": "1", "id": "a", "type": "interactive",
             "interactive": {"type": "button_reply", "button_reply": {"id": "approve:42", "title": "Approve"}}}]}}]}]}
        self.assertEqual(parse_payload(p)[0].button_reply, "approve:42")

    def test_telegram_callback(self):
        from app.channels.telegram import parse_update
        m = parse_update({"callback_query": {"id": "c1", "from": {"id": 5}, "data": "approve:7"}})
        self.assertEqual((m.sender, m.button_reply), ("5", "approve:7"))

    def test_inbound_message_has_media(self):
        self.assertFalse(InboundMessage("telegram", "1").has_media)


if __name__ == "__main__":
    unittest.main()
