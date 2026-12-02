"""ADR-0006: the self-hosted pool stays private, and internal data needs the founder's switch and a list."""
import unittest

import httpx

from app.config import Settings
from app.core.facts import Sensitivity
from app.router.adapters import OBSERVED_LIMITS, build_router
from app.router.policy import CallResult, Priority, QueueTicket

ENV = {"FREELLMAPI_KEY": "k", "FREELLMAPI_URL": "http://127.0.0.1:3001/v1", "FREELLMAPI_PROVIDERS": "cohere"}


def make(env=ENV, via="cohere/command", on=False):
    seen = []

    def handler(req):
        seen.append(str(req.url))
        headers = {"x-routed-via": via} if via else {}
        return httpx.Response(200, headers=headers, json={"choices": [{"message": {"content": "ok"}}]})
    router = build_router(Settings(allow_internal_on_pool=on), env=env, claude_lane_active=False,
                          client=httpx.Client(transport=httpx.MockTransport(handler)))
    return router, seen


class TestPool(unittest.TestCase):
    def setUp(self):
        OBSERVED_LIMITS.clear()

    def test_internal_is_off_by_default(self):
        router, seen = make()
        self.assertIsInstance(router.call("draft", Sensitivity.INTERNAL, {"messages": []}), QueueTicket)
        self.assertEqual(seen, [])

    def test_internal_needs_a_provider_list_too(self):
        router, seen = make(env={k: v for k, v in ENV.items() if k != "FREELLMAPI_PROVIDERS"}, on=True)
        self.assertIsInstance(router.call("draft", Sensitivity.INTERNAL, {"messages": []}), QueueTicket)
        self.assertEqual(seen, [])

    def test_internal_when_switched_on_and_never_confidential(self):
        router, _ = make(on=True)
        self.assertIsInstance(router.call("draft", Sensitivity.INTERNAL, {"messages": []}), CallResult)
        for s in (Sensitivity.CONFIDENTIAL, Sensitivity.PARTICIPANT):
            self.assertIsInstance(router.call("draft", s, {"messages": []}), QueueTicket)

    def test_a_public_only_provider_in_the_list_keeps_internal_data_out(self):
        router, seen = make(env={**ENV, "FREELLMAPI_PROVIDERS": "cohere,google"}, on=True)
        self.assertIsInstance(router.call("draft", Sensitivity.INTERNAL, {"messages": []}), QueueTicket)
        self.assertEqual(seen, [])
        self.assertEqual(OBSERVED_LIMITS["freellmapi"]["blocked"], "google")

    def test_public_address_is_refused(self):
        router, seen = make(env={**ENV, "FREELLMAPI_URL": "https://pool.example.com/v1"})
        self.assertIsInstance(router.call("draft", Sensitivity.PUBLIC, {"messages": []}), QueueTicket)
        self.assertEqual(seen, [])

    def test_answer_from_an_unlisted_provider_is_dropped_and_reported(self):
        for via in ("someoneelse/model", None):
            OBSERVED_LIMITS.clear()
            router, seen = make(via=via, on=True)
            self.assertIsInstance(router.call("draft", Sensitivity.INTERNAL, {"messages": []}), QueueTicket)
            self.assertIn("violation", OBSERVED_LIMITS["freellmapi"])
            router.call("draft", Sensitivity.INTERNAL, {"messages": []})
            self.assertEqual(len(seen), 1)                      # rested: nothing more is sent

    def test_token_budget_keeps_a_share_for_conversation(self):
        router, _ = make()
        groq = router.routes["groq-large"]
        groq.available = True
        router.quotas.consume(groq, router.clock(), 160_000)
        self.assertNotIn(groq, router.candidates("converse", Sensitivity.INTERNAL, Priority.BATCH))
        self.assertIn(groq, router.candidates("converse", Sensitivity.INTERNAL, Priority.INTERACTIVE))


if __name__ == "__main__":
    unittest.main()
