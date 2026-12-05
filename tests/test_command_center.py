"""The command center kit at /api/v1/ui and its live data at /api/v1/live (ADR-0009), offline, synthetic data."""
import os
import re
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi.testclient import TestClient

from app.api import live
from app.api.main import AppState, Secrets, create_app
from app.channels.model import InboundMessage
from app.config import Settings
from app.core.events import Event
from app.dashboard.auth import COOKIE, DashboardAuth, csrf_token
from app.departments.outreach import Stage
from app.gate.outbound import OutboundAction
from app.wiring import build_org
from app.workflows.handoffs import Handoff
from tests.test_e2e_loop import ENV, FakeSender


class Base(unittest.TestCase):
    def setUp(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=env, senders={"telegram": self.tg})
        self.state = AppState(Secrets("tg", "wa", "app"), self.org.dispatcher, outbox=self.org.outbox,
                              auth=DashboardAuth("dash-secret"), org=self.org)
        self.c = TestClient(create_app(self.state), base_url="https://testserver")
        self.sign_in("dhruva")

    def sign_in(self, person):
        cookie = self.state.auth.make_session(person)
        self.c.cookies.set(COOKIE, cookie)
        self.token = csrf_token(self.state.auth, cookie)

    def post(self, url, json=None, csrf=True):
        return self.c.post(url, json=json or {}, headers={"X-CSRF": self.token} if csrf else {})

    def picture(self):
        r = self.c.get("/api/v1/live/state")
        self.assertEqual(r.status_code, 200)
        return r.json()


class TestPage(Base):
    def test_needs_sign_in(self):
        c = TestClient(self.c.app, base_url="https://testserver")
        for url in ("/api/v1/ui", "/api/v1/ui/vendor/three.min.js", "/api/v1/live/state", "/api/v1/live/events",
                    "/api/v1/bootstrap"):
            self.assertEqual(c.get(url).status_code, 401, url)
        c.cookies.set(COOKIE, DashboardAuth("other").make_session("dhruva"))
        self.assertEqual(c.get("/api/v1/live/state").status_code, 401)

    def test_kit_page_loads_nothing_from_outside(self):
        r = self.c.get("/api/v1/ui")
        self.assertEqual(r.status_code, 200)
        self.assertIn("A.R.T.H.U.R.", r.text)
        self.assertIn("connect-src 'self'", r.headers["content-security-policy"])
        self.assertIsNone(re.search(r"(src|href)=\"https?://", r.text))
        self.assertNotIn("cdn.tailwindcss.com", r.text)
        for name in ("three.min.js", "lucide.min.js", "tailwind.css", "fonts.css"):
            self.assertEqual(self.c.get(f"/api/v1/ui/vendor/{name}").status_code, 200, name)
        fonts = self.c.get("/api/v1/ui/vendor/fonts.css").text
        self.assertNotIn("fonts.gstatic.com", fonts)
        font = re.search(r"/api/v1/ui/vendor/(fonts/[^)]+\.woff2)", fonts).group(1)
        self.assertEqual(self.c.get(f"/api/v1/ui/vendor/{font}").status_code, 200)
        for bad in ("tailwind.config.js", "README.md", "../auth.py", "..%2Fauth.py", "fonts/../../auth.py"):
            self.assertEqual(self.c.get(f"/api/v1/ui/vendor/{bad}").status_code, 404, bad)

    def test_no_sample_data_in_the_page(self):
        page = self.c.get("/api/v1/ui").text
        for sample in ("Winter Robotics Bootcamp", "Ananya Sharma", "dev@anantam.org", "NITI Aayog ATL",
                       "aos_tok_9f8a2c41e0", "Saturday, 05 December 2026"):
            self.assertNotIn(sample, page)
        self.assertIn("/api/v1/live/state", page)

    def test_bootstrap_uses_real_permissions(self):
        j = self.c.get("/api/v1/bootstrap").json()
        self.assertEqual(j["user"]["id"], "dhruva")
        self.assertIn("decisions.founder", j["user"]["permissions"])
        self.assertIn("founder", j["role_templates"])

    def test_classic_dashboard_links_and_updates_in_place(self):
        page = self.c.get("/dashboard").text
        self.assertIn('href="/api/v1/ui"', page)
        self.assertIn("new EventSource('/api/v1/live/events')", page)


class TestPicture(Base):
    def test_founder_sees_everything_without_chat_ids(self):
        j = self.picture()
        self.assertEqual(j["person"], "dhruva")
        self.assertTrue(j["founder"])
        for key in ("away", "brief", "leads", "calls", "team"):
            self.assertIsNotNone(j[key], key)
        self.assertFalse(j["away"]["on"])
        self.assertIn("Brief for", j["brief"]["text"])
        names = {p["name"] for p in j["team"]}
        self.assertEqual(names, {"dhruva", "asha", "ravi"})
        self.assertNotIn("telegram:100", str(j["team"]))

    def test_volunteer_sees_only_their_part(self):
        self.sign_in("ravi")
        j = self.picture()
        self.assertFalse(j["founder"])
        for key in ("away", "brief", "leads", "calls", "team"):
            self.assertIsNone(j[key], key)

    def test_funnel_and_calls_from_real_leads(self):
        o = self.org.outreach
        acme, _ = o.add_lead("Acme Foundation", "csr@acme.example.org", "csr", "Funds STEM clubs", "founder")
        acme.touches.append({"on": "2026-12-01", "kind": "email", "note": "", "message_id": "m1"})
        acme.stage, acme.reply_kind, acme.promising = Stage.REPLIED, "wants_call", True
        beta, _ = o.add_lead("Beta Trust", "hi@beta.example.org", "foundation", "Runs school labs", "founder")
        beta.touches.append({"on": "2026-12-01", "kind": "email", "note": "", "message_id": "m2"})
        beta.stage, beta.reply_kind = Stage.MEETING, "wants_call"
        beta.meeting_at = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        j = self.picture()
        self.assertEqual(j["leads"]["total"]["sent"], 2)
        self.assertEqual(j["leads"]["total"]["promising"], 1)
        self.assertIn("2 sent", j["leads"]["words"])
        self.assertEqual([p["org"] for p in j["leads"]["promising"]], ["Acme Foundation"])
        self.assertEqual([w["org"] for w in j["calls"]["waiting"]], ["Acme Foundation"])
        self.assertEqual([a["org"] for a in j["calls"]["agreed"]], ["Beta Trust"])
        self.assertTrue(j["calls"]["can_answer"])
        self.assertIn("Call with Beta Trust", j["brief"]["text"])


class TestActions(Base):
    def test_approve_needs_csrf_then_goes_through_the_desk(self):
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Hello", "ai:social")
        rid = out.request.id
        self.assertEqual([a["id"] for a in self.picture()["approvals"]], [rid])
        self.assertEqual(self.post(f"/api/v1/live/approvals/{rid}/approve", csrf=False).status_code, 403)
        self.assertEqual(out.request.status.value, "pending")
        r = self.post(f"/api/v1/live/approvals/{rid}/approve")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(out.request.status.value, "approved")
        self.assertEqual(r.json()["state"]["approvals"], [])           # the list is current in the same reply
        self.assertEqual(self.post("/api/v1/live/approvals/nope/approve").status_code, 404)
        self.assertEqual(self.post(f"/api/v1/live/approvals/{rid}/publish").status_code, 404)

    def test_volunteer_cannot_approve(self):
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=2), "Hello", "ai:social")
        self.sign_in("ravi")
        self.post(f"/api/v1/live/approvals/{out.request.id}/approve")
        self.assertEqual(out.request.status.value, "pending")

    def test_jobs(self):
        h, _ = self.org.handoffs.create(Handoff("Open the LinkedIn page", "Prepared.", ["Open the link"],
                                                "accounts.open", "pipeline:linkedin"))
        self.assertEqual(self.post(f"/api/v1/live/jobs/{h.id}/cant", {"note": "  "}).status_code, 400)
        r = self.post(f"/api/v1/live/jobs/{h.id}/cant", {"note": "Need the logo file"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((h.status.value, h.note), ("cant", "Need the logo file"))
        self.assertEqual(self.post(f"/api/v1/live/jobs/{h.id}/delete").status_code, 404)

    def test_away_mode_on_and_off_through_the_same_rules_as_chat(self):
        back = (datetime.now(timezone.utc) + timedelta(days=5)).date()
        r = self.post("/api/v1/live/away", {"on": True, "until": back.isoformat()})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Away mode is on", r.json()["messages"][0])
        away = r.json()["state"]["away"]
        self.assertTrue(away["on"])
        self.assertEqual(away["back_on"], back.isoformat())
        self.assertEqual(self.post("/api/v1/live/away", {"on": True, "until": "next week"}).status_code, 400)
        r = self.post("/api/v1/live/away", {"on": False})
        self.assertFalse(r.json()["state"]["away"]["on"])
        self.assertIn("Welcome back", r.json()["messages"][0])

    def test_away_mode_is_for_founders(self):
        self.sign_in("asha")
        r = self.post("/api/v1/live/away", {"on": True})
        self.assertIn("for founders", r.json()["messages"][0])
        self.assertNotIn("asha", self.org.away)


class TestLive(Base):
    def test_pulse_moves_on_events_and_messages(self):
        from app.dashboard.command import fingerprint
        before = fingerprint(self.state)
        self.org.events.publish(Event(type="test.thing", source="test"))
        self.assertNotEqual(fingerprint(self.state), before)
        before = fingerprint(self.state)
        self.org.outbox.send("telegram", "100", "hello")
        self.assertNotEqual(fingerprint(self.state), before)

    def test_stream_says_changed_when_something_happens(self):
        timer = threading.Timer(0.15, lambda: self.org.dispatcher.handle(
            InboundMessage("telegram", "200", text="hello")))
        with mock.patch.object(live, "POLL_SECONDS", 0.05), \
                mock.patch.object(live, "MAX_STREAM_SECONDS", 0.6):
            timer.start()
            r = self.c.get("/api/v1/live/events")
        timer.join()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.text.startswith("event: hello"))
        self.assertIn("event: changed", r.text)


if __name__ == "__main__":
    unittest.main()


class TestKitRouter(Base):
    """The kit's own endpoints, running against the real desk, autonomy and access control."""

    def test_approval_action_goes_through_the_desk(self):
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Hello", "ai:social")
        rid = out.request.id
        url = f"/api/v1/approvals/{rid}/action"
        self.assertEqual(self.c.post(url, json={"action": "approve"}).status_code, 403)       # no CSRF
        r = self.post(url, {"action": "approve"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["status"], out.request.status.value), ("approved", "approved"))
        self.assertEqual(self.post("/api/v1/approvals/nope/action", {"action": "approve"}).status_code, 404)

    def test_changes_with_a_note(self):
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Hello", "ai:social")
        r = self.post(f"/api/v1/approvals/{out.request.id}/action", {"action": "changes", "note": "Shorter, please"})
        self.assertEqual(r.json()["status"], out.request.status.value)
        self.assertEqual(out.request.note, "Shorter, please")

    def test_volunteer_cannot_approve_through_the_kit(self):
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=2), "Hello", "ai:social")
        self.sign_in("ravi")
        self.post(f"/api/v1/approvals/{out.request.id}/action", {"action": "approve"})
        self.assertEqual(out.request.status.value, "pending")

    def test_autonomy_switch_cannot_skip_the_offer(self):
        r = self.c.patch("/api/v1/autonomy/lanes/post:instagram", json={"standing_grant": True},
                         headers={"X-CSRF": self.token})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["standing_grant"])
        self.assertIn("approvals in a row", r.json()["message"])
        self.assertNotIn("post:instagram", self.org.autonomy.grants)

    def test_autonomy_switch_takes_a_lane_back(self):
        self.org.autonomy.grant("post:instagram", "dhruva")
        r = self.c.patch("/api/v1/autonomy/lanes/post:instagram", json={"paused": True},
                         headers={"X-CSRF": self.token})
        self.assertFalse(r.json()["standing_grant"])
        self.assertNotIn("post:instagram", self.org.autonomy.grants)
        self.assertEqual(self.c.patch("/api/v1/autonomy/lanes/nope", json={"paused": True},
                                      headers={"X-CSRF": self.token}).status_code, 404)

    def test_autonomy_is_founder_only(self):
        self.sign_in("asha")
        r = self.c.patch("/api/v1/autonomy/lanes/post:instagram", json={"paused": True},
                         headers={"X-CSRF": self.token})
        self.assertEqual(r.status_code, 403)

    def test_team_roles_need_people_manage(self):
        self.sign_in("asha")
        r = self.post("/api/v1/team/members", {"person_id": "meera", "role_template": "volunteer"})
        self.assertEqual(r.status_code, 403)
        self.sign_in("dhruva")
        self.assertEqual(self.post("/api/v1/team/members", {"person_id": "meera", "role_template": "nope"})
                         .status_code, 400)
        r = self.post("/api/v1/team/members", {"person_id": "meera", "role_template": "volunteer"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.org.access.can("meera", "posts.view"))
        self.assertFalse(self.org.access.can("meera", "decisions.founder"))

    def test_voice_socket_needs_sign_in(self):
        c = TestClient(self.c.app, base_url="https://testserver")
        from starlette.websockets import WebSocketDisconnect
        with self.assertRaises(WebSocketDisconnect), c.websocket_connect("/api/v1/voice/ws") as ws:
            ws.receive_json()

    def test_voice_socket_talks_to_the_dispatcher(self):
        with self.c.websocket_connect("/api/v1/voice/ws") as ws:
            ws.send_json({"type": "voice.utterance", "text": "calls"})
            self.assertEqual(ws.receive_json()["state"], "PROCESSING")
            reply = ws.receive_json()
            self.assertEqual(reply["type"], "arthur.reply")
            self.assertIn("calls", " ".join(reply["payload"]["messages"]).lower())
