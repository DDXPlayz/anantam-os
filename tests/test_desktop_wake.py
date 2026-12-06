"""The desktop wake service (ADR-0014): confidence gate, phrase handling, privacy switch and the local API.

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

    def flush(self):          # decides during the phrase; flush marks it as a phrase-fed engine like Vosk
        return None


class EndpointingEngine:
    """Like the voice thread's engines: sees every frame, decides ~a few frames after the speaker pauses, and
    answers "Did you call me?" with a follow-up hit."""
    sample_rate = 16000
    engine = "stt:fake"

    def __init__(self, hits):
        self.hits, self.quiet, self.loud = list(hits), 0, 0

    def reset(self):
        self.quiet = self.loud = 0

    def accept(self, pcm):
        if pcm == LOUD:
            self.loud, self.quiet = self.loud + 1, 0
            return None
        self.quiet += 1
        if self.loud and self.quiet == 45 and self.hits:      # after this test's 700 ms endpoint
            self.loud = 0
            conf, said, pos = self.hits.pop(0)
            return WakeHit("arthur" if pos != "followup" else "", conf, self.engine, said)  # position set below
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


class FollowUpHit(WakeHit):
    position = "followup"


class EndpointingTests(unittest.TestCase):
    def make(self, hits, scores_followup=False):
        clock = Clock()
        eng = EndpointingEngine(hits)
        svc = WakeService(dict(DEFAULTS), eng, eng.engine, gate=LocalGate(clock=clock), clock=clock)
        events = []
        svc.emit = lambda kind, **data: events.append((kind, data))    # noqa: E731
        return svc, events, clock

    def test_decides_after_the_pause_and_still_sends_the_phrase(self):
        svc, events, clock = self.make([(0.9, "what's on today", "end")])
        speak(svc, clock)
        self.assertIn("wake", kinds(events))
        self.assertEqual(kinds(events)[-1], "utterance")
        self.assertTrue(svc.take_utterance(events[-1][1]["id"]).startswith(b"RIFF"))

    def test_spoken_yes_sends_the_command_from_the_first_phrase(self):
        svc, events, clock = self.make([(0.65, "send the report", "end")])
        speak(svc, clock)
        self.assertEqual(svc.state, "maybe")
        hit = FollowUpHit("", 1.0, "answer", "yes")
        svc.gate.decide = lambda h, arthur_speaking=False: "act"    # the voice thread's gate: "confirmed"
        svc._judge(hit)
        self.assertEqual(kinds(events)[-1], "utterance", "the yes itself is not sent as the command")

    def test_yes_button_with_the_voice_threads_gate_name(self):
        svc, events, clock = self.make([(0.65, "", "end")])
        speak(svc, clock)
        svc.gate.answer = lambda text: "act" if text == "yes" else "ignore"
        svc.confirm("yes")
        self.assertEqual(svc.state, "awake", "name only: wait for the command")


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


class VoiceEngineTogetherTests(unittest.TestCase):
    """The desktop service with the voice work's real engine and gate (app.voice.wake_engine), fake speech-to-text."""

    def run_phrases(self, heard):
        from app.desktop.wake_api import load_detector, make_gate
        from app.voice.stt import Transcript
        said = iter([Transcript(t, c, "fake") for t, c in heard])
        det, engine = load_detector("arthur", transcriber=lambda pcm: next(said))
        gate = make_gate(0.80, 0.55, detector=det)
        self.assertEqual(type(gate).__name__, "WakeGate", "the voice work's gate, not the local copy")
        svc = WakeService(dict(DEFAULTS), det, engine, gate=gate)
        events = []
        svc.emit = lambda kind, **data: events.append((kind, data))    # noqa: E731
        clock = Clock()
        return svc, events, clock

    def test_confident(self):
        svc, events, clock = self.run_phrases([("arthur what's on today", 0.95)])
        speak(svc, clock, loud=25, quiet=60)
        self.assertEqual(kinds(events)[-1], "utterance")

    def test_unsure_then_spoken_yes(self):
        svc, events, clock = self.run_phrases([("arthur send the report", 0.62), ("yes", 0.9)])
        speak(svc, clock, loud=25, quiet=60)
        self.assertEqual(svc.state, "maybe")
        speak(svc, clock, loud=25, quiet=60)
        self.assertEqual(kinds(events)[-1], "utterance", "the first phrase's command is sent, not the yes")
