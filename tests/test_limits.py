"""Measured free-tier limits (Issue 24): headers recorded, 429 rests the route for Retry-After, then falls back."""
import unittest
from datetime import datetime, timedelta, timezone

import httpx

from app.core.facts import Sensitivity
from app.router.adapters import OBSERVED_LIMITS, build_adapters
from app.router.policy import CallResult, Router, default_routes

ENV = {"GROQ_API_KEY": "g", "CLOUDFLARE_API_TOKEN": "c", "CLOUDFLARE_ACCOUNT_ID": "a"}


class TestLimits(unittest.TestCase):
    def setUp(self):
        OBSERVED_LIMITS.clear()

    def test_headers_recorded(self):
        def ok(request):
            return httpx.Response(200, headers={"x-ratelimit-remaining-requests": "998",
                                                "x-ratelimit-remaining-tokens": "199500",
                                                "x-ratelimit-limit-requests": "1000"},
                                  json={"choices": [{"message": {"content": "hi"}}]})
        adapters = build_adapters(client=httpx.Client(transport=httpx.MockTransport(ok)), env=ENV)
        Router(default_routes(), adapters).call("extract", Sensitivity.INTERNAL, {"messages": []})
        self.assertEqual(OBSERVED_LIMITS["groq"]["requests_left"], 998)
        self.assertEqual(OBSERVED_LIMITS["groq"]["tokens_left"], 199500)

    def test_429_rests_route_for_retry_after_and_falls_back(self):
        now = [datetime(2026, 12, 2, 6, tzinfo=timezone.utc)]

        def handler(request):
            if "groq" in str(request.url):
                return httpx.Response(429, headers={"retry-after": "120"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "from cloudflare"}}]})
        adapters = build_adapters(client=httpx.Client(transport=httpx.MockTransport(handler)), env=ENV)
        router = Router(default_routes(), adapters, clock=lambda: now[0])
        res = router.call("extract", Sensitivity.INTERNAL, {"messages": []})
        self.assertIsInstance(res, CallResult)
        self.assertEqual(res.output, "from cloudflare")
        self.assertFalse(router.health.ok("groq-large", now[0] + timedelta(seconds=60)))
        self.assertTrue(router.health.ok("groq-large", now[0] + timedelta(seconds=121)))


if __name__ == "__main__":
    unittest.main()
