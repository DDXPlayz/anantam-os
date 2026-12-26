"""Channel setup: checks and founder linking with fake Telegram/Meta servers (no network, nothing sent)."""
import tempfile
import unittest
from pathlib import Path

import httpx

from tools import channel_setup as cs


def fake(bot_ok=True, updates=None, wa_ok=True):
    calls = []

    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        path = req.url.path
        if path.endswith("/getMe"):
            return httpx.Response(200 if bot_ok else 401,
                                  json={"ok": bot_ok, "result": {"username": "arthur_test_bot"}})
        if path.endswith("/deleteWebhook"):
            return httpx.Response(200, json={"ok": True, "result": True})
        if path.endswith("/getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": updates.pop(0) if updates else []})
        if path.startswith("/v21.0/"):
            return httpx.Response(200 if wa_ok else 400,
                                  json={"verified_name": "Anantam", "display_phone_number": "+91 00000 00000"})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handle)), calls


WA = {"WHATSAPP_TOKEN": "t", "WHATSAPP_PHONE_NUMBER_ID": "123", "WHATSAPP_VERIFY_TOKEN": "v",
      "WHATSAPP_APP_SECRET": "s"}


class CheckTest(unittest.TestCase):
    def test_nothing_set(self):
        http, _ = fake()
        out = "\n".join(cs.check({}, http))
        self.assertIn("no TELEGRAM_BOT_TOKEN", out)
        self.assertIn("nobody linked", out)
        self.assertIn("WhatsApp: not set up", out)

    def test_working_token_and_never_printed(self):
        http, calls = fake()
        out = "\n".join(cs.check({"TELEGRAM_BOT_TOKEN": "123:SECRET"}, http))
        self.assertIn("token works for @arthur_test_bot; mode polling", out)
        self.assertNotIn("SECRET", out)
        self.assertTrue(all(not c.endswith(("/sendMessage", "/messages")) for c in calls))

    def test_refused_token(self):
        http, _ = fake(bot_ok=False)
        self.assertIn("refused", cs.check({"TELEGRAM_BOT_TOKEN": "x"}, http)[0])

    def test_webhook_needs_https_and_secret(self):
        http, _ = fake()
        out = "\n".join(cs.check({"TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_MODE": "webhook"}, http))
        self.assertIn("webhook mode needs", out)

    def test_whatsapp_partial_and_full(self):
        http, _ = fake()
        out = "\n".join(cs.check({"WHATSAPP_TOKEN": "t"}, http))
        self.assertIn("missing WHATSAPP_PHONE_NUMBER_ID", out)
        out = "\n".join(cs.check(dict(WA, PUBLIC_BASE_URL="https://x.example"), http))
        self.assertIn("token works for Anantam", out)
        self.assertIn("WHATSAPP_NUDGE_TEMPLATE", out)
        http, _ = fake(wa_ok=False)
        self.assertIn("refused", "\n".join(cs.check(WA, http)))


class LinkTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.dir.name) / ".env"
        self.env_path.write_text("# keys\nGROQ_API_KEY=keep-me\nTELEGRAM_BOT_TOKEN=123:abc\n", encoding="utf-8")

    def tearDown(self):
        self.dir.cleanup()

    def test_links_first_private_chat(self):
        group = {"update_id": 1, "message": {"chat": {"id": -5, "type": "group"}, "from": {"first_name": "X"}}}
        mine = {"update_id": 2, "message": {"chat": {"id": 777, "type": "private"},
                                            "from": {"first_name": "Dhruva"}}}
        http, calls = fake(updates=[[group], [mine]])
        msg = cs.link_founder({"TELEGRAM_BOT_TOKEN": "123:abc"}, self.env_path, http, "Dhruva",
                              seconds=60, sleep=lambda s: None)
        self.assertIn("Linked Dhruva as the founder ('dhruva')", msg)
        text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("GROQ_API_KEY=keep-me", text)
        self.assertIn("TELEGRAM_BOT_TOKEN=123:abc", text)
        self.assertIn("TEAM_IDS=telegram:777=dhruva", text)
        self.assertIn("TEAM_ROLES=dhruva=founder", text)
        self.assertIn("TELEGRAM_MODE=polling", text)
        self.assertTrue(any(c.endswith("/deleteWebhook") for c in calls))
        self.assertFalse(any(c.endswith("/sendMessage") for c in calls))

    def test_refuses_when_team_already_set(self):
        http, _ = fake()
        msg = cs.link_founder({"TELEGRAM_BOT_TOKEN": "x", "TEAM_IDS": "telegram:1=a"}, self.env_path, http, "a")
        self.assertIn("already set", msg)
        self.assertNotIn("TEAM_IDS", self.env_path.read_text(encoding="utf-8"))

    def test_no_token(self):
        http, _ = fake()
        self.assertIn("No working TELEGRAM_BOT_TOKEN", cs.link_founder({}, self.env_path, http, "a"))

    def test_timeout_writes_nothing(self):
        http, _ = fake()
        msg = cs.link_founder({"TELEGRAM_BOT_TOKEN": "x"}, self.env_path, http, "a", seconds=0)
        self.assertIn("No message arrived", msg)
        self.assertNotIn("TEAM_IDS", self.env_path.read_text(encoding="utf-8"))

    def test_write_env_replaces_in_place(self):
        cs.write_env(self.env_path, {"TELEGRAM_BOT_TOKEN": "new", "TELEGRAM_MODE": "webhook"})
        lines = self.env_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[:3], ["# keys", "GROQ_API_KEY=keep-me", "TELEGRAM_BOT_TOKEN=new"])
        self.assertEqual(lines[-1], "TELEGRAM_MODE=webhook")


if __name__ == "__main__":
    unittest.main()
