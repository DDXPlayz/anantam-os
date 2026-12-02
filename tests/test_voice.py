"""Voice notes: transcribed by Groq Whisper (mocked), then handled exactly like typed messages."""
import os
import tempfile
import unittest

import httpx

from app.channels.model import InboundMessage
from app.channels.senders import WhatsAppSender
from app.config import Settings
from app.router.adapters import build_router
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender


def org_with(transcript: str | None, status=200):
    seen = []

    def ai(request):
        seen.append(request)
        if request.url.path.endswith("/audio/transcriptions"):
            if status != 200:
                return httpx.Response(status)
            return httpx.Response(200, json={"text": transcript})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    router = build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(ai)),
                          claude_lane_active=False)
    tg = PhotoSender({"v1": b"OggS-fake-audio"})
    return build_org(Settings(), env=env, router=router, senders={"telegram": tg}), seen


class TestVoice(unittest.TestCase):
    def test_voice_report_becomes_intake(self):
        org, seen = org_with("session ho gaya, 25 bachche aaye the")
        reply = org.dispatcher.handle(InboundMessage("telegram", "100", media_ids=["v1"], media_kinds=["voice"]))
        self.assertTrue(reply.startswith('Heard: "session ho gaya, 25 bachche aaye the"'))
        self.assertIn("Confirm 25 students", reply)
        req = [r for r in seen if r.url.path.endswith("/audio/transcriptions")][0]
        self.assertIn(b"whisper-large-v3-turbo", req.content)
        self.assertEqual(org.media_pending, [])                 # a voice note is not a photo

    def test_voice_decision_still_read_back(self):
        org, _ = org_with("decided, we will apply for the science fair")
        reply = org.dispatcher.handle(InboundMessage("telegram", "100", media_ids=["v1"], media_kinds=["voice"]))
        self.assertIn("Reply yes to confirm", reply)

    def test_transcription_failure_asks_to_type(self):
        org, _ = org_with(None, status=500)
        reply = org.dispatcher.handle(InboundMessage("telegram", "100", media_ids=["v1"], media_kinds=["voice"]))
        self.assertIn("couldn't make out", reply)

    def test_strangers_voice_never_downloaded(self):
        org, seen = org_with("hello")
        org.dispatcher.handle(InboundMessage("telegram", "999", media_ids=["v1"], media_kinds=["voice"]))
        self.assertEqual(seen, [])


class TestWhatsAppDownload(unittest.TestCase):
    def test_two_step_download(self):
        def handler(request):
            if "graph.facebook.com" in str(request.url):
                return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/media/abc"})
            self.assertEqual(request.headers["authorization"], "Bearer wa-token")
            return httpx.Response(200, content=b"IMAGE")
        s = WhatsAppSender("wa-token", "555", client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.assertEqual(s.download("MEDIA1"), b"IMAGE")


if __name__ == "__main__":
    unittest.main()
