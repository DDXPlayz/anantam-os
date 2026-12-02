"""Setup tools: the Telegram webhook registration."""
import json
import unittest

import httpx

from tools.set_webhook import set_webhook


class TestSetWebhook(unittest.TestCase):
    def test_registers_with_secret(self):
        seen = []

        def tg(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        env = {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_WEBHOOK_SECRET": "s3cret",
               "PUBLIC_BASE_URL": "https://os.example.test/"}
        msg = set_webhook(env, httpx.Client(transport=httpx.MockTransport(tg)))
        self.assertEqual(msg, "Webhook set: https://os.example.test/webhooks/telegram")
        self.assertEqual(seen[0]["secret_token"], "s3cret")
        self.assertNotIn("123:abc", msg)

    def test_refuses_without_https(self):
        self.assertIn("Missing", set_webhook({"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_WEBHOOK_SECRET": "s",
                                              "PUBLIC_BASE_URL": "http://x"}))


class TestHardening(unittest.TestCase):
    def test_scouts_refuse_internal_addresses(self):
        from app.departments.scout import fetch_text
        for url in ("https://127.0.0.1/x", "https://10.0.0.5/", "https://169.254.169.254/latest",
                    "https://localhost/admin", "https://[::1]/", "https://db.internal/"):
            with self.assertRaises(ValueError, msg=url):
                fetch_text(url)

    def test_one_polite_reply_a_day_to_strangers(self):
        from app.channels.model import InboundMessage
        from app.core.events import AuditLog, EventLog
        from app.core.facts import FactStore
        from app.pa.dispatcher import Dispatcher
        d = Dispatcher(FactStore(), EventLog(), AuditLog(), {"telegram:1": "founder"})
        self.assertIsNotNone(d.handle(InboundMessage("telegram", "9", text="hi")))
        self.assertIsNone(d.handle(InboundMessage("telegram", "9", text="hi again")))
        self.assertEqual(len(d.audit.entries()), 2)              # still logged every time


if __name__ == "__main__":
    unittest.main()
