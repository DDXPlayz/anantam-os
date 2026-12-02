"""Dashboard sign-in and page, offline with synthetic data."""
import unittest
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.channels.model import InboundMessage
from app.core.facts import Fact, Sensitivity
from app.dashboard.auth import COOKIE, DashboardAuth
from app.gate.outbound import OutboundAction
from app.pa.dispatcher import Dispatcher
from app.router.policy import Router, default_routes
from tests.test_workflows import TODAY, setup_org


def make(secret="dash-test-secret", base="https://os.example.test"):
    facts, events, audit, access, gate, desk = setup_org()
    d = Dispatcher(facts, events, audit, {"telegram:1": "founder", "telegram:2": "vol"}, desk=desk)
    state = AppState(Secrets("tg", "wa", "app"), d, auth=DashboardAuth(secret), base_url=base,
                     router=Router(default_routes()))
    return state, TestClient(create_app(state), base_url="https://testserver"), desk


def link_token(reply: str) -> str:
    return reply.split("t=")[1].split()[0]


class TestDashboardAuth(unittest.TestCase):
    def test_closed_without_session(self):
        _, c, _ = make()
        self.assertEqual(c.get("/dashboard").status_code, 401)

    def test_pa_link_signs_in_once(self):
        state, c, _ = make()
        reply = state.dispatcher.handle(InboundMessage("telegram", "1", text="dashboard"))
        self.assertIn("https://os.example.test/dashboard/login?t=", reply)
        t = link_token(reply)
        r = c.get(f"/dashboard/login?t={t}", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertIn(COOKIE, r.cookies)
        page = c.get("/dashboard")
        self.assertEqual(page.status_code, 200)
        self.assertIn("· founder ·", page.text)
        # Same link again: refused.
        c2 = TestClient(c.app, base_url="https://testserver")
        self.assertEqual(c2.get(f"/dashboard/login?t={t}").status_code, 401)

    def test_stranger_gets_no_link(self):
        state, _, _ = make()
        reply = state.dispatcher.handle(InboundMessage("telegram", "999", text="dashboard"))
        self.assertNotIn("login", reply)

    def test_no_secret_means_closed(self):
        state, _, _ = make(secret=None)
        reply = state.dispatcher.handle(InboundMessage("telegram", "1", text="/dashboard"))
        self.assertIn("isn't online yet", reply)

    def test_forged_cookie_rejected(self):
        _, c, _ = make()
        c.cookies.set(COOKIE, "founder|9999999999|deadbeef")
        self.assertEqual(c.get("/dashboard").status_code, 401)

    def test_cookie_signed_with_other_secret_rejected(self):
        _, c, _ = make()
        c.cookies.set(COOKIE, DashboardAuth("other-secret").make_session("founder"))
        self.assertEqual(c.get("/dashboard").status_code, 401)

    def test_link_expires(self):
        now = [datetime(2026, 12, 2, 10, tzinfo=timezone.utc)]
        a = DashboardAuth("s", clock=lambda: now[0])
        t = a.issue_link_token("founder")
        now[0] += timedelta(minutes=11)
        self.assertIsNone(a.redeem(t))

    def test_session_expires(self):
        now = [datetime(2026, 12, 2, 10, tzinfo=timezone.utc)]
        a = DashboardAuth("s", clock=lambda: now[0])
        cookie = a.make_session("founder")
        self.assertEqual(a.person_from_session(cookie), "founder")
        now[0] += timedelta(hours=13)
        self.assertIsNone(a.person_from_session(cookie))


class TestDashboardContent(unittest.TestCase):
    def signed_in(self, person_chat="1"):
        state, c, desk = make()
        t = link_token(state.dispatcher.handle(InboundMessage("telegram", person_chat, text="dashboard")))
        c.get(f"/dashboard/login?t={t}")
        return state, c, desk

    def test_shows_pending_and_unconfirmed_and_escapes(self):
        state, c, desk = self.signed_in()
        desk.submit(OutboundAction("post", "instagram", tier=2), "<script>alert(1)</script> Big news",
                    "ai:social", TODAY)
        state.dispatcher.facts.add(Fact(subject="activity:9", kind="participant_count", value=30, source="s",
                                        writer="founder", sensitivity=Sensitivity.INTERNAL, approximate=True))
        page = c.get("/dashboard").text
        self.assertIn('Waiting for approval <span class="n">1</span>', page)
        self.assertIn("about 30", page)
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("groq-large", page)
        self.assertNotIn("anthropic-api", page)          # paid route never shown as an option

    def test_volunteer_sees_not_theirs(self):
        state, c, desk = self.signed_in("2")
        desk.submit(OutboundAction("post", "instagram", tier=2), "x", "ai:social", TODAY)
        self.assertIn("waiting for someone else", c.get("/dashboard").text)

    def test_json_summary(self):
        state, c, desk = self.signed_in()
        j = c.get("/dashboard/summary.json").json()
        self.assertEqual(j["person"], "founder")
        self.assertIn("routes", j)


class DashboardBase(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        from app.config import Settings
        from app.wiring import build_org
        from app.workflows.handoffs import Handoff
        from tests.test_e2e_loop import ENV, FakeSender
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        state = AppState(Secrets("tg", "wa", "app"), self.org.dispatcher, outbox=self.org.outbox,
                         auth=DashboardAuth("dash-secret"), base_url="https://os.example.test", org=self.org)
        self.c = TestClient(create_app(state), base_url="https://testserver")
        reply = self.org.dispatcher.handle(InboundMessage("telegram", "100", text="dashboard"))
        self.c.get(f"/dashboard/login?t={link_token(reply)}")
        self.h, _ = self.org.handoffs.create(Handoff(
            "Open the LinkedIn page", "Everything is prepared.", ["Open the link", "Paste the About text"],
            "accounts.open", "pipeline:linkedin", copy=[["About text", "Anantam brings STEM to <schools>"]],
            link="https://www.linkedin.com/company/setup/new/"))

    def csrf(self, page):
        import re
        return re.search(r'name="csrf" value="(\w+)"', page).group(1)


class TestDashboardActions(DashboardBase):
    def test_guided_job_card(self):
        page = self.c.get("/dashboard").text
        self.assertIn("Open the LinkedIn page", page)
        self.assertIn("Paste the About text", page)
        self.assertIn("Anantam brings STEM to &lt;schools&gt;", page)
        self.assertIn("Open the link", page)
        self.assertIn("I&#x27;ll do it", page)

    def test_done_needs_token(self):
        r = self.c.post(f"/dashboard/jobs/{self.h.id}/done", data={"csrf": "forged"})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(self.h.active)
        token = self.csrf(self.c.get("/dashboard").text)
        r = self.c.post(f"/dashboard/jobs/{self.h.id}/done", data={"csrf": token}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual((self.h.status.value, self.h.done_by), ("done", "dhruva"))

    def test_cant_with_note(self):
        token = self.csrf(self.c.get("/dashboard").text)
        self.c.post(f"/dashboard/jobs/{self.h.id}/cant", data={"csrf": token, "note": "Need the logo file"})
        self.assertEqual((self.h.status.value, self.h.note), ("cant", "Need the logo file"))

    def test_approve_from_dashboard(self):
        from app.gate.outbound import OutboundAction
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Hello", "ai:social")
        token = self.csrf(self.c.get("/dashboard").text)
        self.c.post(f"/dashboard/approvals/{out.request.id}/approve", data={"csrf": token})
        self.assertEqual(out.request.status.value, "approved")

    def test_founder_sees_lists_and_pipelines(self):
        self.org.dispatcher.handle(InboundMessage("telegram", "100", text="send a thank you note to Acme team"))
        self.org.developer.propose("LinkedIn", "social", "Reach CSR teams")
        page = self.c.get("/dashboard").text
        self.assertIn("Department lists", page)
        self.assertIn("LinkedIn (social): proposed", page)
        self.assertIn("Upcoming sessions", page)

    def test_active_leads_listed(self):
        from app.departments.outreach import Stage
        lead, _ = self.org.outreach.add_lead("Acme Foundation", "csr@acme.example.org", "csr",
                                             "Funds STEM labs in Delhi schools", "test")
        lead.stage = Stage.REPLIED
        self.assertIn("Acme Foundation · replied", self.c.get("/dashboard").text)

    def test_actions_need_sign_in(self):
        anon = TestClient(self.c.app, base_url="https://testserver")
        self.assertEqual(anon.post(f"/dashboard/jobs/{self.h.id}/done", data={"csrf": "x"}).status_code, 401)


class TestExports(DashboardBase):
    def test_csv_exports_by_role(self):
        self.org.outreach.add_lead("Acme, Inc", "csr@acme.example.org", "csr", "Funds STEM labs, Delhi", "test")
        r = self.c.get("/dashboard/export/leads.csv")
        self.assertEqual(r.status_code, 200)
        self.assertIn('"Acme, Inc"', r.text)                      # proper CSV quoting
        self.assertIn("attachment", r.headers["content-disposition"])
        self.assertEqual(self.c.get("/dashboard/export/other.csv").status_code, 404)
        anon = TestClient(self.c.app, base_url="https://testserver")
        self.assertEqual(anon.get("/dashboard/export/leads.csv").status_code, 401)


class TestLinkSafety(DashboardBase):
    def test_script_links_never_rendered(self):
        from app.workflows.handoffs import Handoff
        self.org.handoffs.create(Handoff("Bad", "x", ["a"], "accounts.open", "test", link="javascript:alert(1)"))
        page = self.c.get("/dashboard").text
        self.assertNotIn("javascript:alert", page)


if __name__ == "__main__":
    unittest.main()
