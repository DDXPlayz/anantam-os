"""A.R.T.H.U.R.'s spoken voice (Chatterbox, Kokoro on the founder's PC) goes through the router, and the
command center's voice settings are kept on the server."""
import unittest

import httpx

from app.core.facts import Sensitivity
from app.router.adapters import ProviderError, local_speech, with_availability
from app.router.policy import CallResult, Priority, Router, default_routes
from tests.test_command_center import Base

WAV = b"RIFF" + b"\x00" * 40


def speech_router(env, handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    routes = with_availability([r for r in default_routes() if "speak" in r.capabilities], env)
    return Router(routes, {p: local_speech(p, client=client, env=env) for p in ("kokoro", "chatterbox")})


class AdapterTests(unittest.TestCase):
    def test_routes_are_off_until_a_voice_server_is_configured(self):
        routes = with_availability([r for r in default_routes() if "speak" in r.capabilities], {})
        self.assertEqual({r.name: r.available for r in routes}, {"chatterbox-local": False, "kokoro-local": False})
        routes = with_availability([r for r in default_routes() if "speak" in r.capabilities],
                                   {"KOKORO_URL": "http://127.0.0.1:8880", "CHATTERBOX_URL": "https://tts.example.com"})
        self.assertEqual({r.name: r.available for r in routes}, {"chatterbox-local": False, "kokoro-local": True})

    def test_never_paid_and_never_public(self):
        for r in default_routes():
            if "speak" in r.capabilities:
                self.assertFalse(r.paid)
        call = local_speech("kokoro", env={"KOKORO_URL": "https://tts.example.com"})
        with self.assertRaises(ProviderError):
            call(None, {"speak": "hi"})

    def test_chatterbox_gets_the_expressiveness(self):
        seen = {}

        def handler(request):
            seen["url"], seen["body"] = str(request.url), request.read()
            return httpx.Response(200, content=WAV)
        r = speech_router({"CHATTERBOX_URL": "http://127.0.0.1:4123"}, handler)
        res = r.call("speak", Sensitivity.INTERNAL, {"speak": "Good evening, sir.", "exaggeration": 0.8},
                     priority=Priority.INTERACTIVE)
        self.assertIsInstance(res, CallResult)
        self.assertEqual((res.route, res.output), ("chatterbox-local", WAV))
        self.assertEqual(seen["url"], "http://127.0.0.1:4123/v1/audio/speech")
        self.assertEqual(__import__('json').loads(seen["body"])["exaggeration"], 0.8)


class EndpointTests(Base):
    def use_voices(self, env):
        self.org.router = speech_router(env, lambda request: httpx.Response(200, content=WAV))

    def test_engines_report_what_is_running(self):
        """A real local server is asked; an address in the settings is not enough."""
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Quiet(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        server = HTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = {"KOKORO_URL": f"http://127.0.0.1:{server.server_port}", "CHATTERBOX_URL": "http://127.0.0.1:9"}
        self.use_voices(env)
        self.org.router.local_env = env
        got = self.c.get("/api/v1/live/voice/engines").json()
        self.assertEqual(got["engines"], {"chatterbox-turbo": False, "kokoro-82m": True, "browser-neural": True})
        self.assertEqual(got["states"]["chatterbox-turbo"], "set up, but not running")

    def test_speak_returns_audio_from_the_running_voice(self):
        self.use_voices({"KOKORO_URL": "http://127.0.0.1:8880"})
        r = self.post("/api/v1/live/voice/speak", {"text": "Good evening", "engine": "chatterbox-turbo"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["x-voice-route"], "kokoro-local")       # the chosen one is down: the other
        self.assertEqual(r.content, WAV)

    def test_speak_says_so_when_no_voice_runs(self):
        self.assertEqual(self.post("/api/v1/live/voice/speak", {"text": "hi"}).status_code, 503)
        self.use_voices({})
        self.assertEqual(self.post("/api/v1/live/voice/speak", {"text": "hi"}).status_code, 503)

    def test_speak_needs_the_page_token(self):
        self.use_voices({"KOKORO_URL": "http://127.0.0.1:8880"})
        self.assertEqual(self.post("/api/v1/live/voice/speak", {"text": "hi"}, csrf=False).status_code, 403)

    def test_settings_are_kept_and_cleaned(self):
        r = self.post("/api/v1/live/prefs", {"ttsEngine": "kokoro-82m", "endpointSilenceMs": 99999,
                                             "wakePhrase": "<script>", "admin": True})
        prefs = r.json()["prefs"]
        self.assertEqual(prefs["ttsEngine"], "kokoro-82m")
        self.assertEqual(prefs["endpointSilenceMs"], 3000)
        self.assertEqual(prefs["wakePhrase"], "arthur")
        self.assertNotIn("admin", prefs)
        self.assertEqual(self.c.get("/api/v1/live/prefs").json()["prefs"]["ttsEngine"], "kokoro-82m")
        self.sign_in("asha")
        self.assertEqual(self.c.get("/api/v1/live/prefs").json()["prefs"]["ttsEngine"], "chatterbox-turbo")


if __name__ == "__main__":
    unittest.main()
