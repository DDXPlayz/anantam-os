"""The live command center (/api/v1, ADR-0009), offline with synthetic data."""
import os
import re
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi.testclient import TestClient

from app.api import command_center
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
        r = self.c.get("/api/v1/state")
        self.assertEqual(r.status_code, 200)
        return r.json()


class TestPage(Base):
    def test_needs_sign_in(self):
        c = TestClient(self.c.app, base_url="https://testserver")
        for url in ("/api/v1/ui", "/api/v1/ui/app.js", "/api/v1/state", "/api/v1/events"):
            self.assertEqual(c.get(url).status_code, 401, url)
        c.cookies.set(COOKIE, DashboardAuth("other").make_session("dhruva"))
        self.assertEqual(c.get("/api/v1/state").status_code, 401)

    def test_page_is_self_contained_with_strict_csp(self):
        r = self.c.get("/api/v1/ui")
        self.assertEqual(r.status_code, 200)
        csp = r.headers["content-security-policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertEqual(r.headers["x-frame-options"], "DENY")
        self.assertIn(f'data-csrf="{self.token}"', r.text)
        self.assertNotIn("{{", r.text)
        self.assertNotIn("<script>", r.text)                       # no inline script
        for asset in ("app.js", "app.css"):
            a = self.c.get(f"/api/v1/ui/{asset}")
            self.assertEqual(a.status_code, 200)
            # Nothing from outside: no CDN scripts, web fonts or trackers.
            self.assertIsNone(re.search(r"https?://(?!/)", a.text.replace("https?:\\/\\/", "")), asset)
            self.assertNotIn("innerHTML", a.text)
        self.assertEqual(self.c.get("/api/v1/ui/main.py").status_code, 404)
        self.assertEqual(self.c.get("/api/v1/ui/..%2Fcommand.py").status_code, 404)

    def test_classic_dashboard_links_and_updates_in_place(self):
        page = self.c.get("/dashboard").text
        self.assertIn('href="/api/v1/ui"', page)
        self.assertIn("new EventSource('/api/v1/events')", page)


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
        self.assertEqual(self.post(f"/api/v1/approvals/{rid}/approve", csrf=False).status_code, 403)
        self.assertEqual(out.request.status.value, "pending")
        r = self.post(f"/api/v1/approvals/{rid}/approve")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(out.request.status.value, "approved")
        self.assertEqual(r.json()["state"]["approvals"], [])           # the list is current in the same reply
        self.assertEqual(self.post("/api/v1/approvals/nope/approve").status_code, 404)
        self.assertEqual(self.post(f"/api/v1/approvals/{rid}/publish").status_code, 404)

    def test_volunteer_cannot_approve(self):
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=2), "Hello", "ai:social")
        self.sign_in("ravi")
        self.post(f"/api/v1/approvals/{out.request.id}/approve")
        self.assertEqual(out.request.status.value, "pending")

    def test_jobs(self):
        h, _ = self.org.handoffs.create(Handoff("Open the LinkedIn page", "Prepared.", ["Open the link"],
                                                "accounts.open", "pipeline:linkedin"))
        self.assertEqual(self.post(f"/api/v1/jobs/{h.id}/cant", {"note": "  "}).status_code, 400)
        r = self.post(f"/api/v1/jobs/{h.id}/cant", {"note": "Need the logo file"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((h.status.value, h.note), ("cant", "Need the logo file"))
        self.assertEqual(self.post(f"/api/v1/jobs/{h.id}/delete").status_code, 404)

    def test_away_mode_on_and_off_through_the_same_rules_as_chat(self):
        back = (datetime.now(timezone.utc) + timedelta(days=5)).date()
        r = self.post("/api/v1/away", {"on": True, "until": back.isoformat()})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Away mode is on", r.json()["messages"][0])
        away = r.json()["state"]["away"]
        self.assertTrue(away["on"])
        self.assertEqual(away["back_on"], back.isoformat())
        self.assertEqual(self.post("/api/v1/away", {"on": True, "until": "next week"}).status_code, 400)
        r = self.post("/api/v1/away", {"on": False})
        self.assertFalse(r.json()["state"]["away"]["on"])
        self.assertIn("Welcome back", r.json()["messages"][0])

    def test_away_mode_is_for_founders(self):
        self.sign_in("asha")
        r = self.post("/api/v1/away", {"on": True})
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
        with mock.patch.object(command_center, "POLL_SECONDS", 0.05), \
                mock.patch.object(command_center, "MAX_STREAM_SECONDS", 0.6):
            timer.start()
            r = self.c.get("/api/v1/events")
        timer.join()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.text.startswith("event: hello"))
        self.assertIn("event: changed", r.text)


if __name__ == "__main__":
    unittest.main()
