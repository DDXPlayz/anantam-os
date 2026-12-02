import unittest
from datetime import datetime, timezone

from app.core.facts import Sensitivity
from app.router.policy import (CallResult, Priority, QueueTicket, Router, RouterError,
                               default_routes)

NOW = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)


def ok_adapter(route, payload):
    return f"{route.name}:{payload}"


def failing_adapter(route, payload):
    raise TimeoutError("rate limited")


ALL_PROVIDERS = ["gemini", "groq", "cloudflare", "openrouter", "core_cpu", "worker", "claude_lane",
                 "anthropic_api"]


class RouterPolicyTests(unittest.TestCase):
    def router(self, **kw):
        adapters = {p: ok_adapter for p in ALL_PROVIDERS}
        adapters.update(kw.pop("adapters", {}))
        return Router(default_routes(**kw), adapters, clock=lambda: NOW)

    def test_paid_route_is_never_selected(self):
        r = self.router()
        for cap in ("reason", "draft"):
            for s in Sensitivity:
                self.assertNotIn("anthropic-api", [x.name for x in r.candidates(cap, s, Priority.BATCH)])

    def test_participant_data_stays_local(self):
        r = self.router(allow_confidential_groq=True, allow_confidential_cloudflare=True, worker_online=True)
        names = {x.provider for x in r.candidates("transcribe", Sensitivity.PARTICIPANT, Priority.BATCH)}
        self.assertTrue(names <= {"core_cpu", "worker"})

    def test_public_only_providers_never_see_internal(self):
        r = self.router()
        providers = {x.provider for x in r.candidates("draft", Sensitivity.INTERNAL, Priority.BATCH)}
        self.assertNotIn("gemini", providers)
        self.assertNotIn("openrouter", providers)

    def test_confidential_needs_founder_switch(self):
        off = {x.provider for x in self.router().candidates("transcribe", Sensitivity.CONFIDENTIAL,
                                                             Priority.BATCH)}
        self.assertNotIn("groq", off)
        on = {x.provider for x in self.router(allow_confidential_groq=True)
              .candidates("transcribe", Sensitivity.CONFIDENTIAL, Priority.BATCH)}
        self.assertIn("groq", on)

    def test_fallback_on_failure_then_queue(self):
        r = self.router(adapters={"groq": failing_adapter, "claude_lane": failing_adapter,
                                  "cloudflare": failing_adapter, "core_cpu": failing_adapter,
                                  "worker": failing_adapter})
        res = r.call("reason", Sensitivity.INTERNAL, "x")
        self.assertIsInstance(res, QueueTicket)
        self.assertEqual(len(r.queue), 1)

    def test_falls_back_to_next_permitted_route(self):
        r = self.router(adapters={"claude_lane": failing_adapter})
        res = r.call("reason", Sensitivity.INTERNAL, "x")
        self.assertIsInstance(res, CallResult)
        self.assertNotEqual(res.route, "claude-lane")

    def test_quota_exhaustion_queues(self):
        r = self.router(claude_lane_active=False)
        route = r.routes["openrouter-free"]
        for _ in range(route.daily_requests):
            r.quotas.consume(route, NOW)
        self.assertNotIn("openrouter-free",
                         [x.name for x in r.candidates("reason", Sensitivity.PUBLIC, Priority.INTERACTIVE)])

    def test_independent_family_preferred(self):
        r = self.router()
        first = r.candidates("reason", Sensitivity.PUBLIC, Priority.BATCH, avoid_families={"claude"})[0]
        self.assertNotEqual(first.family, "claude")

    def test_missing_data_class_fails_closed(self):
        with self.assertRaises(RouterError):
            self.router().call("draft", "public", "x")


if __name__ == "__main__":
    unittest.main()
