"""WhatsApp's 24-hour window: queued messages wait, one approved template nudge a day reopens the window."""
import os
import tempfile
import unittest

from app.channels.senders import SendError
from app.config import Settings
from app.wiring import build_org
from tests.test_e2e_loop import ENV


class WindowSender:
    def __init__(self):
        self.open = False
        self.sent, self.templates = [], []

    def send(self, to, text, buttons=None):
        if not self.open:
            raise SendError("whatsapp: HTTP 400")
        self.sent.append(text)

    def send_template(self, to, name, language="en"):
        self.templates.append((to, name))


class TestWindow(unittest.TestCase):
    def test_nudge_once_then_deliver_when_window_opens(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   TEAM_IDS="whatsapp:919900000001=dhruva", TEAM_ROLES="dhruva=founder",
                   WHATSAPP_NUDGE_TEMPLATE="anantam_updates")
        wa = WindowSender()
        org = build_org(Settings(), env=env, senders={"whatsapp": wa})
        org.message("dhruva", "Brief for today")
        org.message("dhruva", "A job for you")
        org.deliver()
        org.deliver()
        self.assertEqual(wa.templates, [("919900000001", "anantam_updates")])     # once, not per message
        self.assertEqual(len(org.outbox.messages), 2)                             # still queued
        wa.open = True                                                            # the founder replied
        org.deliver()
        self.assertEqual(wa.sent, ["Brief for today", "A job for you"])
        self.assertEqual(org.outbox.messages, [])


if __name__ == "__main__":
    unittest.main()
