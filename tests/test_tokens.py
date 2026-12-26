"""Tokens are checked daily, an Instagram-login token is renewed in time, and the founder hears before posting stops."""
import os
import tempfile
import time
import unittest

import httpx

from app.channels.senders import WhatsAppSender
from app.config import Settings
from app.core.journal import Journal
from app.departments.platforms import FacebookPage, PlatformError, YouTubeShorts
from app.departments.publisher import InstagramPublisher
from app.departments.tokens import DAY, fingerprint
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


class Meta:
    """Graph API and graph.instagram.com, faked: which tokens are valid and when they expire."""

    def __init__(self):
        self.calls, self.debug, self.ig_valid, self.refresh = [], {}, True, None

    def __call__(self, request):
        p = dict(request.url.params)
        self.calls.append((request.url.host, request.url.path))
        if request.url.path.endswith("/debug_token"):
            data = self.debug.get(p["input_token"])
            if data is None:
                return httpx.Response(400, json={"error": {"type": "OAuthException", "code": 190}})
            return httpx.Response(200, json={"data": data})
        if request.url.path == "/refresh_access_token":
            if self.refresh is None:
                return httpx.Response(400, json={"error": {"type": "OAuthException", "code": 10}})
            return httpx.Response(200, json={"access_token": self.refresh, "token_type": "bearer",
                                             "expires_in": 60 * DAY})
        if request.url.path.endswith("/me"):
            if self.ig_valid:
                return httpx.Response(200, json={"user_id": "17"})
            return httpx.Response(400, json={"error": {"type": "OAuthException", "code": 190}})
        return httpx.Response(404)


class Base(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "a.db")
        self.tg = FakeSender()
        self.meta = Meta()

    def build(self, **extra):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=self.path, IG_USER_ID="17", IG_ACCESS_TOKEN="ig-env")
        env.update(extra)
        org = build_org(Settings(), env=env, senders={"telegram": self.tg}, journal=Journal(self.path))
        client = httpx.Client(transport=httpx.MockTransport(self.meta))
        ig = org.publisher.instagram
        org.publisher.instagram = InstagramPublisher("17", ig.token, client=client, login=ig.login)
        return org, client

    def told(self):
        return [t for to, t, _ in self.tg.sent if to == "100" and t.startswith("System note")]


class InstagramLogin(Base):
    def test_refreshes_saves_and_prefers_the_saved_token(self):
        org, _ = self.build()
        self.meta.refresh = "ig-new"
        self.assertEqual(org.check_tokens(), [])
        self.assertEqual(org.publisher.instagram.token, "ig-new")
        rec = org.token_states["instagram"]
        self.assertEqual(rec["from"], fingerprint("ig-env"))
        self.assertGreater(rec["expires_at"], time.time() + 59 * DAY)
        again, _ = self.build()                                  # after a restart: the refreshed token is used
        self.assertEqual(again.publisher.instagram.token, "ig-new")
        self.assertNotIn("ig-new", " ".join(t for _, t, _ in self.tg.sent))

    def test_not_refreshed_again_while_far_from_expiry(self):
        org, _ = self.build()
        self.meta.refresh = "ig-new"
        org.check_tokens()
        n = sum(path == "/refresh_access_token" for _, path in self.meta.calls)
        org.check_tokens()
        self.assertEqual(sum(path == "/refresh_access_token" for _, path in self.meta.calls), n)

    def test_a_new_token_in_the_secret_file_wins(self):
        org, _ = self.build()
        self.meta.refresh = "ig-new"
        org.check_tokens()
        org.save_state()
        fresh, _ = self.build(IG_ACCESS_TOKEN="ig-from-founder")
        self.assertEqual(fresh.publisher.instagram.token, "ig-from-founder")

    def test_invalid_token_alerts_the_founder(self):
        org, _ = self.build()
        self.meta.ig_valid = False                               # refresh refused, and Instagram rejects it
        alerts = org.check_tokens()
        self.assertEqual(len(alerts), 1)
        self.assertIn("Instagram access token has expired or is no longer valid", alerts[0])
        self.assertIn("IG_ACCESS_TOKEN", alerts[0])
        self.assertTrue(self.told())
        self.assertNotIn("ig-env", " ".join(self.told()))

    def test_near_expiry_that_cannot_be_renewed_alerts(self):
        org, _ = self.build()
        org.token_states["instagram"] = {"from": fingerprint("ig-env"), "expires_at": int(time.time() + 3 * DAY)}
        alerts = org.check_tokens()
        self.assertEqual(len(alerts), 1)
        self.assertIn("runs out in", alerts[0])
        self.assertIn("couldn't", alerts[0])

    def test_network_failure_is_not_called_expired(self):
        def down(request):
            raise httpx.ConnectError("down")
        org, _ = self.build()
        client = httpx.Client(transport=httpx.MockTransport(down))
        org.publisher.instagram = InstagramPublisher("17", "ig-env", client=client)
        self.assertEqual(org.check_tokens(), [])
        self.assertIn("Couldn't check the Instagram token", org.tokens.errors[-1])


class FacebookIssued(Base):
    def test_debug_token_for_page_whatsapp_and_facebook_login(self):
        org, client = self.build(IG_LOGIN="facebook", META_APP_ID="app", META_APP_SECRET="sec")
        now = time.time()
        self.meta.debug = {"ig-env": {"is_valid": True, "expires_at": 0},
                           "page-tok": {"is_valid": True, "expires_at": int(now + 2 * DAY)}}
        org.publisher.facebook = FacebookPage("9", "page-tok", client=client)
        org.senders["whatsapp"] = WhatsAppSender("wa-tok", "123", client=client)     # unknown to Meta: invalid
        alerts = org.check_tokens()
        self.assertEqual(len(alerts), 2)
        self.assertTrue(any("Facebook Page access token runs out in 1 day" in a or
                            "Facebook Page access token runs out in 2 days" in a for a in alerts))
        self.assertTrue(any("WhatsApp access token has expired" in a for a in alerts))
        self.assertFalse(any(path == "/refresh_access_token" for _, path in self.meta.calls))   # no refresh here
        self.assertEqual(org.publisher.instagram.token, "ig-env")

    def test_ops_surfaces_a_failed_check(self):
        org, _ = self.build()
        org.tokens.errors.append("Couldn't check the WhatsApp token today (ConnectError); I'll try again tomorrow.")
        from app.wiring_ops import health_issues
        self.assertIn("tokens", health_issues(org, __import__("datetime").datetime.now()))

    def test_scheduled_daily(self):
        org, _ = self.build()
        self.assertIn("token_check", [j.name for j in org.scheduler.jobs])


class YouTube(Base):
    def google(self, status, body):
        return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)))

    def test_rejected_refresh_token_is_named(self):
        yt = YouTubeShorts("c", "s", "r", client=self.google(400, {"error": "invalid_grant"}))
        with self.assertRaises(PlatformError) as cm:
            yt.check_token()
        self.assertTrue(cm.exception.token_rejected)
        self.assertIn("rejected the YouTube refresh token", str(cm.exception))
        self.assertNotIn("HTTP 400", str(cm.exception))

    def test_other_failures_are_not_called_rejected(self):
        yt = YouTubeShorts("c", "s", "r", client=self.google(503, {}))
        with self.assertRaises(PlatformError) as cm:
            yt.check_token()
        self.assertFalse(cm.exception.token_rejected)

    def test_daily_check_alerts(self):
        org, _ = self.build()
        self.meta.refresh = "ig-new"
        org.publisher.youtube = YouTubeShorts("c", "s", "r", client=self.google(400, {"error": "invalid_grant"}))
        alerts = org.check_tokens()
        self.assertEqual(len(alerts), 1)
        self.assertIn("YOUTUBE_REFRESH_TOKEN", alerts[0])


if __name__ == "__main__":
    unittest.main()
