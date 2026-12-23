"""VOICE_NOTES_LOCAL=1: recordings are heard on Anantam's own machine or not at all."""
import unittest
from unittest import mock

import httpx

from app.router.adapters import build_router, whisper_port_clash
from app.config import Settings
from app.voice.stt import RouterTranscriber, hear

KEYS = {"GROQ_API_KEY": "k", "CLOUDFLARE_API_TOKEN": "k", "CLOUDFLARE_ACCOUNT_ID": "a",
        "CORE_CPU_URL": "http://127.0.0.1:11434/v1"}
WHISPER = {"WHISPER_URL": "http://127.0.0.1:8001"}


class TestVoiceLocal(unittest.TestCase):
    def ask(self, env, *, whisper_up=True):
        hosts = []

        def handler(req):
            hosts.append(f"{req.url.host}:{req.url.port}")
            if req.url.port == 8001 and not whisper_up:
                return httpx.Response(500)
            return httpx.Response(200, json={"text": "session done", "result": {"text": "session done"}})
        env = {**KEYS, **env}
        router = build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(handler)))
        return hear(router, b"audio", "voice.ogg", env=env), hosts, router

    def test_default_falls_back_to_the_cloud(self):
        (text, _), hosts, _ = self.ask(WHISPER, whisper_up=False)
        self.assertEqual(text, "session done")
        self.assertIn("api.groq.com:None", hosts)

    def test_local_only_hears_locally(self):
        (text, problem), hosts, _ = self.ask({**WHISPER, "VOICE_NOTES_LOCAL": "1"})
        self.assertEqual((text, problem), ("session done", ""))
        self.assertEqual(hosts, ["127.0.0.1:8001"])

    def test_local_only_never_reaches_the_cloud_when_whisper_is_off(self):
        for env, up in ((WHISPER, False), ({}, True)):
            (text, problem), hosts, router = self.ask({**env, "VOICE_NOTES_LOCAL": "1"}, whisper_up=up)
            self.assertEqual(text, "")
            self.assertIn("type it", problem)
            self.assertFalse([h for h in hosts if not h.startswith("127.0.0.1:8001")])
            self.assertEqual(router.health.errors.get("core-cpu", 0), 0)      # the local text model stays healthy

    def test_local_only_stops_if_a_cloud_route_ever_offers_the_same_ability(self):
        _, _, router = self.ask(WHISPER)
        router.routes["groq-whisper"].capabilities.add("transcribe_scored")
        self.assertEqual(hear(router, b"audio", "v.ogg", env={"VOICE_NOTES_LOCAL": "1"})[0], "")

    def test_wake_listening_follows_the_same_rule(self):
        for up, heard in ((True, "session done"), (False, None)):
            with mock.patch.dict("os.environ", {"VOICE_NOTES_LOCAL": "1"}):
                _, hosts, router = self.ask(WHISPER, whisper_up=up)
                hosts.clear()
                got = RouterTranscriber(router)(b"\0\0" * 1600)
            self.assertEqual(got and got.text, heard)
            self.assertEqual(set(hosts), {"127.0.0.1:8001"})

    def test_whisper_on_arthurs_own_port_is_switched_off(self):
        self.assertTrue(whisper_port_clash({"WHISPER_URL": "http://127.0.0.1:8000"}))
        self.assertTrue(whisper_port_clash({"WHISPER_URL": "http://localhost:9000", "AOS_PORT": "9000"}))
        self.assertFalse(whisper_port_clash({"WHISPER_URL": "http://127.0.0.1:8000", "AOS_PORT": "9000"}))
        self.assertFalse(whisper_port_clash({"WHISPER_URL": "http://100.64.1.2:8000"}))
        self.assertFalse(whisper_port_clash({}))
        (text, _), hosts, _ = self.ask({"WHISPER_URL": "http://127.0.0.1:8000"})
        self.assertEqual(hosts, ["api.groq.com:None"])


if __name__ == "__main__":
    unittest.main()
