"""Children's data goes only to Anantam's own machines (Ollama on the server or the founder's PC over Tailscale)."""
import json
import unittest

import httpx

from app.config import Settings
from app.core.facts import Sensitivity
from app.router.adapters import build_router, is_private_url
from app.router.policy import CallResult, QueueTicket


def router_with(env, seen):
    def handler(request):
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"choices": [{"message": {"content": "local answer"}}]})
    return build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(handler)),
                        claude_lane_active=False)


class TestLocalAI(unittest.TestCase):
    def test_participant_data_goes_to_server_ollama(self):
        seen = []
        r = router_with({"CORE_CPU_URL": "http://127.0.0.1:11434/v1", "GROQ_API_KEY": "g"}, seen)
        res = r.call("summarise", Sensitivity.PARTICIPANT, {"messages": [{"role": "user", "content": "Riya ..."}]})
        self.assertIsInstance(res, CallResult)
        self.assertEqual((res.route, res.output), ("core-cpu", "local answer"))
        self.assertEqual(seen[0][0], "http://127.0.0.1:11434/v1/chat/completions")
        self.assertEqual(seen[0][1]["model"], "qwen2.5:3b")
        self.assertFalse(any("groq" in u for u, _ in seen))

    def test_pc_worker_over_tailscale(self):
        seen = []
        r = router_with({"WORKER_URL": "http://100.101.102.103:11434/v1"}, seen)
        res = r.call("draft", Sensitivity.PARTICIPANT, {"messages": []})
        self.assertEqual(res.route, "pc-worker")
        self.assertEqual(seen[0][1]["model"], "qwen2.5:7b")

    def test_public_address_refused(self):
        seen = []
        r = router_with({"CORE_CPU_URL": "https://ollama.example.com/v1"}, seen)
        res = r.call("summarise", Sensitivity.PARTICIPANT, {"messages": []})
        self.assertIsInstance(res, QueueTicket)                 # never sent anywhere
        self.assertEqual(seen, [])

    def test_no_local_route_means_queue(self):
        seen = []
        r = router_with({"GROQ_API_KEY": "g"}, seen)
        self.assertIsInstance(r.call("summarise", Sensitivity.PARTICIPANT, {"messages": []}), QueueTicket)
        self.assertEqual(seen, [])

    def test_private_url_rules(self):
        for url in ("http://127.0.0.1:11434/v1", "http://localhost:11434", "http://192.168.1.20:11434",
                    "http://100.64.0.5:11434", "http://desktop.tail1234.ts.net:11434"):
            self.assertTrue(is_private_url(url), url)
        for url in ("http://8.8.8.8:11434", "https://api.example.com", "http://ollama.example.com"):
            self.assertFalse(is_private_url(url), url)


if __name__ == "__main__":
    unittest.main()
