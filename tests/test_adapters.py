"""Provider adapters, tested against a fake HTTP transport. No network, no real keys."""
import json
import unittest
from datetime import datetime, timezone

import httpx

from app.core.facts import Sensitivity
from app.router.adapters import PROVIDERS, REASONING_ROOM, ProviderError, build_adapters, openai_compatible
from app.router.policy import CallResult, Priority, QueueTicket, Router, default_routes

FAKE_ENV = {"GROQ_API_KEY": "test-groq", "GEMINI_API_KEY": "test-gemini",
            "OPENROUTER_API_KEY": "test-or", "CLOUDFLARE_API_TOKEN": "test-cf",
            "CLOUDFLARE_ACCOUNT_ID": "acct123"}


def routes_by_name():
    return {r.name: r for r in default_routes()}


class Recorder:
    def __init__(self, status=200, content="hello"):
        self.requests = []
        self.status, self.content = status, content

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "x"})
        return httpx.Response(200, json={"choices": [{"message": {"content": self.content}}]})


class TestOpenAICompatible(unittest.TestCase):
    def adapter(self, provider, rec, env=FAKE_ENV):
        return openai_compatible(PROVIDERS[provider], client=httpx.Client(transport=httpx.MockTransport(rec)),
                                 env=env)

    def test_groq_request_shape(self):
        rec = Recorder(content="ok")
        out = self.adapter("groq", rec)(routes_by_name()["groq-large"],
                                        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 50})
        self.assertEqual(out, "ok")
        req = rec.requests[0]
        self.assertEqual(str(req.url), "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(req.headers["authorization"], "Bearer test-groq")
        body = json.loads(req.content)
        self.assertEqual(body["model"], "openai/gpt-oss-120b")
        # A reasoning model: short thinking, with its own room on top of the 50 the answer may use.
        self.assertEqual(body["max_tokens"], 50 + REASONING_ROOM)
        self.assertEqual(body["reasoning_effort"], "low")

    def test_cloudflare_account_in_url(self):
        rec = Recorder()
        self.adapter("cloudflare", rec)(routes_by_name()["cf-small"], {"messages": []})
        self.assertIn("/accounts/acct123/ai/v1/chat/completions", str(rec.requests[0].url))

    def test_cloudflare_without_account_fails_before_network(self):
        rec = Recorder()
        env = {k: v for k, v in FAKE_ENV.items() if k != "CLOUDFLARE_ACCOUNT_ID"}
        with self.assertRaises(ProviderError):
            self.adapter("cloudflare", rec, env)(routes_by_name()["cf-small"], {"messages": []})
        self.assertEqual(rec.requests, [])

    def test_missing_key_fails_before_network(self):
        rec = Recorder()
        with self.assertRaises(ProviderError):
            self.adapter("groq", rec, env={})(routes_by_name()["groq-large"], {"messages": []})
        self.assertEqual(rec.requests, [])

    def test_model_override_from_env(self):
        rec = Recorder()
        env = dict(FAKE_ENV, MODEL_GROQ_LARGE="some/new-model")
        self.adapter("groq", rec, env)(routes_by_name()["groq-large"], {"messages": []})
        self.assertEqual(json.loads(rec.requests[0].content)["model"], "some/new-model")

    def test_rate_limit_raises(self):
        with self.assertRaises(ProviderError):
            self.adapter("groq", Recorder(status=429))(routes_by_name()["groq-large"], {"messages": []})

    def test_paid_route_never_called(self):
        rec = Recorder()
        paid = routes_by_name()["anthropic-api"]
        with self.assertRaises(ProviderError):
            self.adapter("groq", rec)(paid, {"messages": []})
        self.assertEqual(rec.requests, [])

    def test_no_adapter_exists_for_paid_provider(self):
        self.assertNotIn("anthropic_api", build_adapters(env=FAKE_ENV))


class TestRouterWithAdapters(unittest.TestCase):
    def test_falls_back_from_rate_limited_groq(self):
        def handler(request):
            if "groq" in str(request.url):
                return httpx.Response(429)
            return httpx.Response(200, json={"choices": [{"message": {"content": "from fallback"}}]})
        adapters = build_adapters(client=httpx.Client(transport=httpx.MockTransport(handler)), env=FAKE_ENV)
        router = Router(default_routes(), adapters,
                        clock=lambda: datetime(2026, 12, 2, 6, tzinfo=timezone.utc))
        res = router.call("extract", Sensitivity.INTERNAL, {"messages": []}, priority=Priority.INTERACTIVE)
        self.assertIsInstance(res, CallResult)
        self.assertNotEqual(res.route, "groq-large")
        self.assertEqual(res.output, "from fallback")

    def test_participant_data_never_reaches_cloud(self):
        seen = []

        def handler(request):
            seen.append(str(request.url))
            return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})
        adapters = build_adapters(client=httpx.Client(transport=httpx.MockTransport(handler)), env=FAKE_ENV)
        res = Router(default_routes(), adapters).call("summarise", Sensitivity.PARTICIPANT, {"messages": []})
        self.assertIsInstance(res, QueueTicket)     # no local adapter wired yet -> queued, never sent
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
