"""The desktop wake service (ADR-0013): confidence gate, phrase handling, privacy switch and the local API.

Audio is synthetic: loud frames for speech, silence between. A fake wake engine scores a phrase as if it heard
"Arthur" with a given confidence, so the tests check what the service does with a score, not speech recognition.
"""
from __future__ import annotations

import array
import json
import socket
import unittest
import urllib.error
import urllib.request

from app.desktop.audio import FRAME_SAMPLES, Segmenter, rms
from app.desktop.service import DEFAULTS, WakeService, serve
from app.desktop.vosk_detector import parse_result
from app.desktop.wake_api import ACT, CONFIRM, IGNORE, EngineUnavailable, LocalGate, WakeHit, load_detector

LOUD = array.array("h", [4000, -4000] * (FRAME_SAMPLES // 2)).tobytes()
QUIET = bytes(FRAME_SAMPLES * 2)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FakeEngine:
    """Says "Arthur" was heard on the n-th frame of a phrase, with the next scores in line."""
    sample_rate = 16000
    engine = "fake"

    def __init__(self, scores, at_frame=5, transcript=""):
        self.scores, self.at, self.transcript = list(scores), at_frame, transcript
        self.n = 0

    def reset(self):
        self.n = 0

    def accept(self, pcm):
        self.n += 1
        if self.n == self.at and self.scores:
            return WakeHit("arthur", self.scores.pop(0), "fake", self.transcript)
        return None


def make(scores, transcript="", **cfg):
    clock = Clock()
    gate = LocalGate(clock=clock)
    svc = WakeService({**DEFAULTS, **cfg}, FakeEngine(scores, transcript=transcript), "fake", gate=gate, clock=clock)
    events = []
    svc.emit = lambda kind, **data: events.append((kind, data))    # noqa: E731 - capture instead of SSE
    return svc, events, clock


def speak(svc, clock, loud=20, quiet=50):
    for _ in range(loud):
        svc.process(LOUD)
        clock.t += 0.02
    for _ in range(quiet):
        svc.process(QUIET)
        clock.t += 0.02


def kinds(events):
    return [k for k, _ in events if k != "level"]


class GateTests(unittest.TestCase):
    def test_thresholds(self):
        clock = Clock()
        g = LocalGate(clock=clock)
        self.assertEqual(g.decide(WakeHit("arthur", 0.92, "x")), ACT)
        self.assertEqual(g.decide(WakeHit("arthur", 0.30, "x")), IGNORE)
        self.assertEqual(g.decide(WakeHit("arthur", 0.65, "x")), CONFIRM)
        clock.t += 1.5
        self.assertEqual(g.decide(WakeHit("arthur", 0.60, "x")), ACT, "a second hit within 2 s acts")

    def test_second_hit_too_late_asks_again(self):
        clock = Clock()
        g = LocalGate(clock=clock)
        g.decide(WakeHit("arthur", 0.6, "x"))
        clock.t += 3
        self.assertEqual(g.decide(WakeHit("arthur", 0.6, "x")), CONFIRM)

    def test_never_while_arthur_speaks(self):
        self.assertEqual(LocalGate().decide(WakeHit("arthur", 0.99, "x"), arthur_speaking=True), IGNORE)

    def test_bad_thresholds(self):
        with self.assertRaises(ValueError):
            LocalGate(act_at=0.5, confirm_at=0.7)

    def test_answer_yes(self):
        g = LocalGate()
        g.decide(WakeHit("arthur", 0.6, "x"))
        self.assertEqual(g.answer_confirm("yes"), ACT)
        g.decide(WakeHit("arthur", 0.6, "x"))
        self.assertEqual(g.answer_confirm("no"), IGNORE)


class SegmenterTests(unittest.TestCase):
    def test_phrase_start_and_end(self):
        seg = Segmenter(endpoint_ms=200)
        out = [e[0] for f in [QUIET] * 10 + [LOUD] * 10 + [QUIET] * 15 for e in seg.feed(f)]
        self.assertEqual(out.count("start"), 1)
        self.assertEqual(out.count("end"), 1)
        self.assertGreater(rms(LOUD), 3000)

    def test_steady_hum_is_not_speech(self):
        seg = Segmenter()
        hum = array.array("h", [150, -150] * (FRAME_SAMPLES // 2)).tobytes()
        self.assertFalse(any(seg.feed(hum) for _ in range(200)))


class ServiceTests(unittest.TestCase):
    def test_name_and_command_in_one_breath(self):
        svc, events, clock = make([0.95], transcript="what's on today")
        speak(svc, clock)
        self.assertEqual(kinds(events)[-3:], ["wake", "state", "utterance"])
        uid = events[-1][1]["id"]
        wav = svc.take_utterance(uid)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertIsNone(svc.take_utterance(uid), "handed over once, then forgotten")

    def test_name_then_pause_then_command(self):
        svc, events, clock = make([0.9])
        speak(svc, clock)
        self.assertIn("wake", kinds(events))
        self.assertNotIn("utterance", kinds(events))
        self.assertEqual(svc.state, "awake")
        speak(svc, clock)
        self.assertEqual(kinds(events)[-1], "utterance")
        self.assertEqual(svc.state, "idle")

    def test_no_command_times_out(self):
        svc, events, clock = make([0.9])
        speak(svc, clock)
        clock.t += 10
        svc.tick()
        self.assertEqual(kinds(events)[-1], "timeout")
        self.assertEqual(svc.state, "idle")

    def test_low_confidence_does_nothing(self):
        svc, events, clock = make([0.3])
        speak(svc, clock)
        self.assertNotIn("wake", kinds(events))
        self.assertEqual(svc.state, "idle")
        self.assertEqual(svc.last_hit["confidence"], 0.3, "the score is still shown for tuning")

    def test_unsure_asks_then_acts_on_second_hit(self):
        svc, events, clock = make([0.65, 0.62])
        speak(svc, clock, quiet=40)
        self.assertEqual(svc.state, "maybe")
        self.assertIn("maybe", kinds(events))
        speak(svc, clock, quiet=40)
        self.assertIn("wake", kinds(events))

    def test_unsure_then_yes_button(self):
        svc, events, clock = make([0.65])
        speak(svc, clock, quiet=10)
        svc.confirm("yes")
        self.assertEqual(svc.state, "awake")

    def test_mic_off_hears_nothing(self):
        svc, events, clock = make([0.99])
        svc.set_mic(False)
        speak(svc, clock)
        self.assertEqual(svc.state, "off")
        self.assertNotIn("wake", kinds(events))
        self.assertFalse(svc.listen_now(), "the hotkey can't open a closed mic")

    def test_hotkey_needs_no_wake_word(self):
        svc, events, clock = make([])
        self.assertTrue(svc.listen_now())
        speak(svc, clock)
        self.assertEqual(kinds(events)[-1], "utterance")
        wake = next(d for k, d in events if k == "wake")
        self.assertEqual(wake["engine"], "hotkey")

    def test_ignores_its_own_voice(self):
        svc, events, clock = make([0.99])
        svc.set_speaking(True)
        speak(svc, clock)
        self.assertNotIn("wake", kinds(events))

    def test_engine_missing_is_reported_not_fatal(self):
        with self.assertRaises(EngineUnavailable):
            load_detector("arthur", vosk_model="")


class VoskParseTests(unittest.TestCase):
    def test_parse(self):
        raw = json.dumps({"result": [{"word": "arthur", "conf": 0.87}, {"word": "[unk]", "conf": 0.5}]})
        hit = parse_result(raw, "arthur")
        self.assertAlmostEqual(hit.confidence, 0.87)
        self.assertEqual(hit.transcript, "[unk]")
        self.assertIsNone(parse_result(json.dumps({"result": [{"word": "[unk]", "conf": 1}]}), "arthur"))
        self.assertIsNone(parse_result("not json", "arthur"))


class ApiTests(unittest.TestCase):
    def setUp(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.svc, self.events, _ = make([])
        self.httpd = serve(self.svc, "tok", self.port)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, path, body=None, token="tok"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"X-Arthur-Token": token})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def test_token_required(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.call("/status", token="wrong")
        self.assertEqual(e.exception.code, 403)

    def test_status_and_privacy_switch(self):
        self.assertTrue(self.call("/status")["mic"])
        seen = []
        self.svc.on_mic = seen.append
        self.assertFalse(self.call("/mic", {"on": False})["mic"])
        self.assertEqual(seen, [False], "the device itself is closed, not just ignored")
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.call("/listen", {})
        self.assertEqual(e.exception.code, 409)

    def test_problems_wait_for_the_tray(self):
        self.svc.emit = WakeService.emit.__get__(self.svc)
        self.svc.emit("error", message="Microphone: none found")
        self.assertEqual(self.call("/status")["notice"], "Microphone: none found")

    def test_binds_to_this_pc_only(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
