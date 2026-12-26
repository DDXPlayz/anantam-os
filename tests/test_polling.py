"""Telegram polling and the secret file."""
import json
import os
import tempfile
import unittest

import httpx

from app.channels.telegram_poll import TelegramPoller
from app.envfile import load_env_file


class TestPoller(unittest.TestCase):
    def test_offsets_and_dispatch(self):
        batches = [[{"update_id": 10, "message": {"message_id": 1, "from": {"id": 5}, "text": "hi"}},
                    {"update_id": 11, "callback_query": {"id": "c", "from": {"id": 5}, "data": "approve:1"}}],
                   []]
        seen_bodies, got = [], []

        def handler(req):
            if req.url.path.endswith("/getUpdates"):
                seen_bodies.append(json.loads(req.content))
                return httpx.Response(200, json={"ok": True, "result": batches.pop(0)})
            return httpx.Response(200, json={"ok": True})
        p = TelegramPoller("123:abc", got.append, client=httpx.Client(transport=httpx.MockTransport(handler)))
        p.start()
        self.assertEqual(p.poll_once(0), 2)
        self.assertEqual([m.text or m.button_reply for m in got], ["hi", "approve:1"])
        self.assertEqual(p.poll_once(0), 0)
        self.assertEqual(seen_bodies[1]["offset"], 12)          # acknowledged

    def test_network_error_counted(self):
        def handler(req):
            raise httpx.ConnectError("down")
        p = TelegramPoller("t", lambda m: None, client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.assertEqual(p.poll_once(0), 0)
        self.assertEqual(p.errors, 1)


class TestEnvFile(unittest.TestCase):
    def test_reads_without_overriding(self):
        path = os.path.join(tempfile.mkdtemp(), ".env")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# comment\nA=1\nB = \"two\"\nC=already\nnot a line\n")
        env = {"C": "kept"}
        self.assertEqual(load_env_file(path, env), 2)
        self.assertEqual(env, {"A": "1", "B": "two", "C": "kept"})

    def test_missing_file(self):
        self.assertEqual(load_env_file(os.path.join(tempfile.mkdtemp(), "none"), {}), 0)


class TestSetupMode(unittest.TestCase):
    def test_tells_id_when_no_team(self):
        from app.channels.model import InboundMessage
        from app.core.events import AuditLog, EventLog
        from app.core.facts import FactStore
        from app.pa.dispatcher import Dispatcher
        d = Dispatcher(FactStore(), EventLog(), AuditLog(), {})
        self.assertIn("telegram:42", d.handle(InboundMessage("telegram", "42", text="hi")))
        d.team["telegram:42"] = "founder"
        self.assertNotIn("Setup", d.handle(InboundMessage("telegram", "7", text="hi")))


class TestMenu(unittest.TestCase):
    def test_start_registers_menu(self):
        seen = []

        def handler(req):
            seen.append(req.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"ok": True})
        TelegramPoller("t", lambda m: None, client=httpx.Client(transport=httpx.MockTransport(handler))).start()
        self.assertEqual(seen, ["getWebhookInfo", "deleteWebhook", "setMyCommands"])


class TestOneCopyOnly(unittest.TestCase):
    """A second Arthur (the PC while the server runs) must not fight over the bot's messages."""

    @staticmethod
    def poller(handler, **kw):
        return TelegramPoller("t", lambda m: None, client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)

    def test_webhook_set_elsewhere_stops_polling_without_deleting_it(self):
        seen = []

        def handler(req):
            name = req.url.path.rsplit("/", 1)[-1]
            seen.append(name)
            if name == "getWebhookInfo":
                hook = {"url": "https://os.example.org/webhooks/telegram"}
                return httpx.Response(200, json={"ok": True, "result": hook})
            return httpx.Response(200, json={"ok": True})
        p = self.poller(handler)
        self.assertFalse(p.start())
        self.assertIn("webhook", p.stopped)
        self.assertNotIn("deleteWebhook", seen, "the server's webhook is left alone")

    def test_take_over_on_purpose(self):
        seen = []

        def handler(req):
            name = req.url.path.rsplit("/", 1)[-1]
            seen.append(name)
            if name == "getWebhookInfo":
                return httpx.Response(200, json={"ok": True, "result": {"url": "https://old.example.org/hook"}})
            return httpx.Response(200, json={"ok": True})
        p = self.poller(handler, take_over=True)
        self.assertTrue(p.start())
        self.assertIsNone(p.stopped)
        self.assertIn("deleteWebhook", seen)

    def test_conflict_409_stops_polling(self):
        def handler(req):
            return httpx.Response(409, json={"ok": False, "error_code": 409,
                                             "description": "Conflict: terminated by other getUpdates request"})
        p = self.poller(handler)
        self.assertEqual(p.poll_once(0), 0)
        self.assertIsNone(p.stopped, "one 409 can be a restart race")
        self.assertEqual(p.poll_once(0), 0)
        self.assertIn("another copy", p.stopped)

    def test_a_good_answer_resets_the_conflict_count(self):
        answers = [409, 200, 409]

        def handler(req):
            code = answers.pop(0)
            return httpx.Response(code, json={"ok": code == 200, "result": []})
        p = self.poller(handler)
        for _ in range(3):
            p.poll_once(0)
        self.assertIsNone(p.stopped)


if __name__ == "__main__":
    unittest.main()
