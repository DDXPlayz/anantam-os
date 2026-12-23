"""Wake word confidence (ADR-0013): detectors, the gate, local Whisper, the API. Synthetic audio only."""
import array
import json
import math
import os
import random
import tempfile
import unittest

import httpx

from app.router.adapters import local_whisper, with_availability
from app.router.policy import Router, default_routes
from app.voice import wake_engine as wk
from app.voice.stt import RouterTranscriber, Transcript, pcm_to_wav, transcript_from_verbose, wav_to_pcm

RATE = 16000


# -- synthetic audio ------------------------------------------------------------------------------------------
def tone(ms, freq=220.0, amp=6000):
    n = RATE * ms // 1000
    return array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))).tobytes()


def silence(ms):
    return b"\x00\x00" * (RATE * ms // 1000)


def noise(ms, amp=60, seed=1):
    r = random.Random(seed)
    return array.array("h", (r.randint(-amp, amp) for _ in range(RATE * ms // 1000))).tobytes()


def say(ms=900, freq=220.0):
    """A synthetic 'utterance': quiet room, a voiced stretch, then the silence that ends a turn."""
    return noise(300) + tone(ms, freq) + silence(1000)


def feed(detector, audio, chunk=640):
    hits = []
    for i in range(0, len(audio), chunk):
        h = detector.accept(audio[i:i + chunk])
        if h:
            hits.append(h)
    return hits


class Scripted:
    """A transcriber that returns what the test says was spoken, and remembers what it was given."""

    def __init__(self, *items):
        self.items = list(items)
        self.calls = []

    def __call__(self, pcm, rate=RATE):
        self.calls.append(len(pcm))
        item = self.items.pop(0) if self.items else None
        if isinstance(item, Exception):
            raise item
        return item


class FakeOWW:
    """openWakeWord's predict(): a fixed score while the 80 ms chunk is loud, 0 otherwise."""

    def __init__(self, score):
        self.score = score
        self.resets = 0

    def predict(self, x):
        loud = math.sqrt(sum(int(v) ** 2 for v in x) / len(x)) > 1000
        return {"arthur": self.score if loud else 0.01}

    def reset(self):
        self.resets += 1


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# -- the name in a transcript -----------------------------------------------------------------------------------
class TestFindName(unittest.TestCase):
    def test_start_end_only_middle(self):
        self.assertEqual(wk.find_name("Arthur, what's on today?"), ("start", "what's on today?", 1.0))
        self.assertEqual(wk.find_name("what's on today, Arthur?"), ("end", "what's on today", 1.0))
        self.assertEqual(wk.find_name("Hey Arthur."), ("only", "", 1.0))
        self.assertEqual(wk.find_name("I told Arthur yesterday")[0], "")
        self.assertEqual(wk.find_name("the author of the book")[0], "")
        pos, rest, q = wk.find_name("Artur remind me at five")
        self.assertEqual((pos, rest, q), ("start", "remind me at five", 0.85))
        self.assertEqual(wk.find_name("A.R.T.H.U.R. status")[0], "start")

    def test_yes_no(self):
        for t in ("yes", "Yeah.", "haan", "yes I did", "yep go ahead"):
            self.assertEqual(wk.yes_or_no(t), "yes", t)
        for t in ("no", "Nope", "nahi", "no I didn't", "never mind"):
            self.assertEqual(wk.yes_or_no(t), "no", t)
        self.assertEqual(wk.yes_or_no("what's the weather"), "")

    def test_fuse(self):
        self.assertEqual(wk.fuse(None, 0.9, 1.0), 0.9)
        self.assertEqual(wk.fuse(None, None, 1.0), 0.6)              # unknown STT score: ask, don't act
        self.assertAlmostEqual(wk.fuse(0.9, 0.9, 1.0), 0.9)
        self.assertLess(wk.fuse(0.95, 0.9, 0.0), 0.6)                # the words lack the name: doubt the model


# -- detectors on synthetic audio -------------------------------------------------------------------------------
class TestTranscriptDetector(unittest.TestCase):
    def test_named_utterance_is_a_hit_with_preroll(self):
        stt = Scripted(Transcript("Arthur, what's my day?", 0.92, "whisper-local"))
        d = wk.create_detector(engine="stt", transcriber=stt)
        hits = feed(d, say(900))
        self.assertEqual(len(hits), 1)
        h = hits[0]
        self.assertEqual((h.position, h.transcript, h.engine), ("start", "what's my day?", "stt:whisper-local"))
        self.assertAlmostEqual(h.confidence, 0.92)
        self.assertGreaterEqual(h.duration_ms, 900)                  # pre-roll kept the opening syllable
        self.assertGreater(h.rms, 1000)

    def test_quiet_room_and_noise_never_call_the_transcriber(self):
        stt = Scripted()
        d = wk.create_detector(engine="stt", transcriber=stt)
        self.assertEqual(feed(d, noise(3000, amp=150) + silence(1500)), [])
        self.assertEqual(stt.calls, [])

    def test_a_click_is_not_speech(self):
        stt = Scripted(Transcript("Arthur", 0.9, "w"))
        d = wk.create_detector(engine="stt", transcriber=stt)
        self.assertEqual(feed(d, silence(300) + tone(60) + silence(1200)), [])
        self.assertEqual(stt.calls, [])

    def test_name_in_the_middle_or_absent_is_no_hit(self):
        stt = Scripted(Transcript("I told Arthur yesterday", 0.95, "w"), Transcript("lunch at one", 0.9, "w"))
        d = wk.create_detector(engine="stt", transcriber=stt)
        self.assertEqual(feed(d, say() + say()), [])
        self.assertEqual(d.last_check["position"], "")

    def test_transcriber_failure_does_not_crash_the_loop(self):
        stt = Scripted(RuntimeError("down"), Transcript("Arthur stop", 0.9, "w"))
        d = wk.create_detector(engine="stt", transcriber=stt)
        hits = feed(d, say() + say())
        self.assertEqual([h.transcript for h in hits], ["stop"])

    def test_follow_up_needs_no_name(self):
        clock = Clock()
        stt = Scripted(Transcript("and tomorrow?", 0.8, "w"))
        d = wk.create_detector(engine="stt", transcriber=stt, clock=clock)
        d.follow_up(8)
        (h,) = feed(d, say())
        self.assertEqual((h.position, h.phrase, h.transcript), ("followup", "", "and tomorrow?"))

    def test_long_monologue_is_cut(self):
        stt = Scripted(Transcript("Arthur " + "word " * 50, 0.9, "w"))
        d = wk.create_detector(engine="stt", transcriber=stt, max_utterance_ms=3000)
        hits = feed(d, tone(5000) + silence(1000))
        self.assertEqual(len(hits), 1)
        self.assertLessEqual(hits[0].duration_ms, 3600)


class TestOpenWakeWordDetector(unittest.TestCase):
    def test_model_only(self):
        d = wk.create_detector(engine="openwakeword", model=FakeOWW(0.87))
        (h,) = feed(d, say(1000))
        self.assertEqual((h.engine, h.confidence, h.wake_score), ("openwakeword", 0.87, 0.87))

    def test_two_stage_confirms_with_whisper(self):
        stt = Scripted(Transcript("Arthur, open the inbox", 0.9, "whisper-local"))
        d = wk.create_detector(model=FakeOWW(0.8), transcriber=stt)
        (h,) = feed(d, say(1000))
        self.assertEqual(h.engine, "openwakeword+whisper-local")
        self.assertEqual(h.transcript, "open the inbox")
        self.assertAlmostEqual(h.confidence, 0.55 * 0.8 + 0.45 * 0.9, places=3)

    def test_sound_alike_is_doubted_by_whisper(self):
        stt = Scripted(Transcript("the author said", 0.9, "w"))
        d = wk.create_detector(model=FakeOWW(0.9), transcriber=stt)
        (h,) = feed(d, say(1000))
        self.assertLess(h.confidence, 0.55)
        self.assertEqual(wk.WakeGate().decide(h), "ignore")

    def test_low_model_score_skips_transcription(self):
        stt = Scripted()
        d = wk.create_detector(model=FakeOWW(0.1), transcriber=stt)
        self.assertEqual(feed(d, say(1000)), [])
        self.assertEqual(stt.calls, [])
        self.assertEqual(d.last_check["wake_score"], 0.1)

    def test_listening_flag_during_a_candidate(self):
        d = wk.create_detector(engine="openwakeword", model=FakeOWW(0.9))
        feed(d, noise(200) + tone(600))
        self.assertTrue(d.listening)
        feed(d, silence(1000))
        self.assertFalse(d.listening)

    def test_auto_falls_back_to_transcript_check(self):
        d = wk.create_detector(model_path="/nonexistent/arthur.onnx", transcriber=Scripted())
        self.assertIsInstance(d, wk.TranscriptWakeDetector)

    def test_nothing_available_raises(self):
        with self.assertRaises(wk.WakeEngineUnavailable):
            wk.create_detector(model_path="/nonexistent/arthur.onnx")


# -- the gate ---------------------------------------------------------------------------------------------------
def hit(conf, text="what's next", position="start", **kw):
    return wk.WakeHit("arthur", conf, "test", text, position=position, duration_ms=kw.pop("ms", 800), **kw)


class TestGate(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.log = wk.WakeLog(os.path.join(tempfile.mkdtemp(), "wake.jsonl"))
        self.gate = wk.WakeGate(log=self.log, clock=self.clock)

    def tick(self, s):
        self.clock.t += s

    def test_thresholds(self):
        self.assertEqual(self.gate.decide(hit(0.85)), "act")
        self.assertEqual(self.gate.last.command, "what's next")
        self.tick(5)
        self.assertEqual(self.gate.decide(hit(0.6)), "confirm")
        self.assertEqual(self.gate.last.say, "Did you call me?")
        self.tick(10)
        self.assertEqual(self.gate.decide(hit(0.4)), "ignore")
        self.assertEqual(self.gate.last.reason, "low confidence")

    def test_sensitivity_setting_moves_thresholds(self):
        self.gate.settings = wk.WakeSettings.from_prefs({"wakeSensitivity": "high"})
        self.assertEqual(self.gate.thresholds(), (0.7, 0.45))
        self.assertEqual(self.gate.decide(hit(0.72)), "act")
        self.gate.settings = wk.WakeSettings.from_prefs({"wakeSensitivity": "low", "wakeActAt": 0.9})
        self.assertEqual(self.gate.thresholds(), (0.9, 0.65))
        self.gate.settings = wk.WakeSettings.from_prefs({"wakeActAt": 0})          # 0 = use the preset
        self.assertEqual(self.gate.thresholds(), (0.8, 0.55))

    def test_confirm_then_yes_acts_on_the_original_command(self):
        self.assertEqual(self.gate.decide(hit(0.6, "send the report")), "confirm")
        self.tick(2.5)
        self.assertEqual(self.gate.decide(hit(1.0, "yes", position="followup")), "act")
        self.assertEqual(self.gate.last.command, "send the report")

    def test_confirm_then_no_counts_a_false_trigger(self):
        self.gate.decide(hit(0.6))
        self.assertEqual(self.gate.answer("no"), "ignore")
        self.assertEqual(len(self.gate.declines), 1)

    def test_named_twice_within_two_seconds(self):
        self.assertEqual(self.gate.decide(hit(0.6, "")), "confirm")
        self.tick(1.2)
        self.assertEqual(self.gate.decide(hit(0.58, "call Ravi")), "act")
        self.assertEqual(self.gate.last.reason, "named twice")
        self.assertEqual(self.gate.last.command, "call Ravi")

    def test_unanswered_check_expires(self):
        self.gate.decide(hit(0.6))
        self.tick(11)
        self.assertEqual(self.gate.decide(hit(1.0, "yes", position="followup")), "ignore")   # a stray "yes"
        self.assertEqual(self.gate.decide(hit(0.9, "what about tomorrow", position="followup")), "act")
        self.assertEqual(self.gate.last.reason, "follow-up")

    def test_cooldown_and_short_clicks(self):
        self.assertEqual(self.gate.decide(hit(0.9)), "act")
        self.tick(0.5)
        self.assertEqual(self.gate.decide(hit(0.95)), "ignore")
        self.assertEqual(self.gate.last.reason, "cooldown")
        self.tick(5)
        self.assertEqual(self.gate.decide(hit(0.95, ms=120)), "ignore")
        self.assertEqual(self.gate.last.reason, "too short")

    def test_self_hearing_guard_while_arthur_speaks(self):
        self.assertEqual(self.gate.decide(hit(0.85, position="end"), arthur_speaking=True), "ignore")
        self.assertEqual(self.gate.last.reason, "self-hearing guard")
        self.assertEqual(self.gate.decide(hit(0.6), arthur_speaking=True), "ignore")       # never asks over itself
        self.assertEqual(self.gate.decide(hit(0.95, "stop"), arthur_speaking=True), "act")
        self.assertEqual(self.gate.last.reason, "barge-in")

    def test_repeated_false_triggers_raise_the_bar_then_relax(self):
        for _ in range(4):
            self.gate.decide(hit(0.6))
            self.gate.answer("no")
            self.tick(3)
        self.assertEqual(self.gate.raised(), 0.06)
        self.assertEqual(self.gate.thresholds(), (0.86, 0.61))
        self.assertEqual(self.gate.decide(hit(0.84)), "confirm")                         # would have acted before
        self.tick(700)
        self.assertEqual(self.gate.raised(), 0.0)

    def test_log_has_scores_but_no_words_by_default(self):
        self.gate.decide(hit(0.9, "private plans", wake_score=0.88, stt_confidence=0.93))
        (e,) = self.log.recent()
        self.assertEqual((e["action"], e["confidence"], e["wake_score"], e["stt_confidence"]),
                         ("act", 0.9, 0.88, 0.93))
        self.assertNotIn("private plans", json.dumps(e))
        self.assertEqual(e["words"], 2)
        self.gate.settings.log_text = True
        self.tick(5)
        self.gate.decide(hit(0.9, "say it"))
        self.assertEqual(self.log.recent()[-1]["text"], "say it")

    def test_log_is_capped(self):
        log = wk.WakeLog(os.path.join(tempfile.mkdtemp(), "w.jsonl"), keep=20)
        for i in range(200):
            log.write({"i": i, "pad": "x" * 300})
        self.assertLessEqual(len(log.recent(1000)), 40)
        self.assertEqual(log.recent(1)[0]["i"], 199)

    def test_tuning_report_suggests_less_sensitive_after_many_noes(self):
        for _ in range(4):
            self.gate.decide(hit(0.6))
            self.gate.answer("no")
            self.tick(3)
        r = wk.tuning_report(self.log.recent(), self.gate.settings)
        self.assertEqual((r["said_no"], r["suggest"]), (4, "low"))

    def test_end_to_end_synthetic_audio_through_detector_and_gate(self):
        stt = Scripted(Transcript("Arthur, add a note", 0.62, "w"), Transcript("yes", 0.9, "w"))
        d = wk.create_detector(engine="stt", transcriber=stt, clock=self.clock)
        gate = wk.WakeGate(detector=d, clock=self.clock)
        (h1,) = feed(d, say())
        self.assertEqual(gate.decide(h1), "confirm")          # unsure: asks, and opens the answer window
        (h2,) = feed(d, say(400))
        self.assertEqual(h2.position, "followup")
        self.assertEqual(gate.decide(h2), "act")
        self.assertEqual(gate.last.command, "add a note")


# -- speech to text -------------------------------------------------------------------------------------------
VERBOSE = {"text": " Arthur, what's next?", "segments": [
    {"text": " Arthur, what's next?", "avg_logprob": -0.1, "no_speech_prob": 0.02}]}


class TestSTT(unittest.TestCase):
    def test_wav_round_trip(self):
        pcm = tone(100)
        self.assertEqual(wav_to_pcm(pcm_to_wav(pcm)), (pcm, RATE))
        with self.assertRaises(ValueError):
            wav_to_pcm(b"not audio")

    def test_verbose_confidence(self):
        t = transcript_from_verbose(VERBOSE, "whisper-local")
        self.assertAlmostEqual(t.confidence, round(math.exp(-0.1) * 0.98, 3))
        mumble = transcript_from_verbose({"text": "uh", "segments": [
            {"text": "uh", "avg_logprob": -1.4, "no_speech_prob": 0.7}]})
        self.assertLess(mumble.confidence, 0.1)
        self.assertIsNone(transcript_from_verbose({"text": "hi"}).confidence)

    def test_local_whisper_adapter(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["body"] = request.content
            return httpx.Response(200, json=VERBOSE)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        call = local_whisper(client=client, env={"WHISPER_URL": "http://127.0.0.1:8000"})
        route = next(r for r in default_routes() if r.name == "whisper-local")
        out = call(route, {"audio": pcm_to_wav(tone(50)), "scored": True, "prompt": "Arthur"})
        self.assertIsInstance(out, Transcript)
        self.assertEqual(out.text, "Arthur, what's next?")
        self.assertIn("/v1/audio/transcriptions", seen["url"])
        self.assertIn(b"verbose_json", seen["body"])
        self.assertEqual(call(route, {"audio": b"x"}), "Arthur, what's next?")      # plain transcribe: text
        with self.assertRaises(Exception):
            local_whisper(client=client, env={"WHISPER_URL": "http://8.8.8.8:8000"})(route, {"audio": b"x"})

    def test_route_on_only_with_a_private_url(self):
        def state(env):
            return next(r for r in with_availability(default_routes(), env) if r.name == "whisper-local").available
        self.assertTrue(state({"WHISPER_URL": "http://127.0.0.1:8000"}))
        self.assertFalse(state({"WHISPER_URL": "https://whisper.example.com"}))
        self.assertFalse(state({}))

    def test_router_transcriber_prefers_local_then_falls_back(self):
        routes = with_availability(default_routes(), {"WHISPER_URL": "http://127.0.0.1:8000", "GROQ_API_KEY": "k"})
        r = Router(routes, {"whisper_local": lambda route, p: (Transcript("Arthur hi", 0.9, "whisper-local")
                                                             if p.get("scored") else "Arthur hi"),
                            "groq": lambda route, p: "Arthur hi (groq)"})
        t = RouterTranscriber(r)(tone(50))
        self.assertEqual((t.text, t.confidence), ("Arthur hi", 0.9))

        def down(route, p):
            raise RuntimeError("local whisper is off")
        r2 = Router(with_availability(default_routes(allow_confidential_groq=True),
                                      {"WHISPER_URL": "http://127.0.0.1:8000", "GROQ_API_KEY": "k"}),
                    {"whisper_local": down, "groq": lambda route, p: "Arthur hi"})
        hear = RouterTranscriber(r2)
        t2 = hear(tone(50))
        self.assertEqual((t2.text, t2.confidence, hear.last_route), ("Arthur hi", None, "groq-whisper"))

    def test_nothing_to_transcribe_with_queues_nothing(self):
        r = Router(with_availability(default_routes(), {}), {})
        self.assertIsNone(RouterTranscriber(r)(tone(50)))
        self.assertEqual(r.queue, [])


# -- the API ----------------------------------------------------------------------------------------------------
class TestWakeAPI(unittest.TestCase):
    def setUp(self):
        from tests.test_command_center import Base
        b = Base()
        b.setUp()
        self.b = b

    def test_decide_confirm_answer_log_tuning(self):
        b = self.b
        s = b.c.get("/api/v1/live/wake/settings").json()
        self.assertEqual((s["act_at"], s["confirm_at"], s["verify_prompt"]), (0.8, 0.55, "Did you call me?"))
        r = b.post("/api/v1/live/wake/decide", {"confidence": 0.62, "transcript": "plan the week",
                                                 "position": "start", "duration_ms": 900}).json()
        self.assertEqual((r["action"], r["say"]), ("confirm", "Did you call me?"))
        r = b.post("/api/v1/live/wake/answer", {"text": "yes"}).json()
        self.assertEqual((r["action"], r["command"]), ("act", "plan the week"))
        self.assertEqual(b.post("/api/v1/live/wake/decide", {}).status_code, 400)
        self.assertEqual(b.post("/api/v1/live/wake/decide", {"confidence": 0.9}, csrf=False).status_code, 403)
        log = b.c.get("/api/v1/live/wake/log").json()["entries"]
        self.assertEqual([e["action"] for e in log], ["confirm", "act"])
        self.assertIn("suggest", b.c.get("/api/v1/live/wake/tuning").json())

    def test_sensitivity_saved_in_prefs_applies(self):
        b = self.b
        p = b.post("/api/v1/live/prefs", {"wakeSensitivity": "high", "wakeActAt": 5}).json()["prefs"]
        self.assertEqual((p["wakeSensitivity"], p["wakeActAt"]), ("high", 0))      # 5 is refused
        self.assertEqual(b.c.get("/api/v1/live/wake/settings").json()["act_at"], 0.7)

    def test_listen_transcribes_through_the_router(self):
        b = self.b
        routes = with_availability(default_routes(), {"WHISPER_URL": "http://127.0.0.1:8000"})
        b.org.router = Router(routes, {"whisper_local": lambda route, p: Transcript("Arthur, what's next?",
                                                                                  0.93, "whisper-local")})
        r = b.c.post("/api/v1/live/wake/listen", content=pcm_to_wav(say()),
                     headers={"X-CSRF": b.token, "content-type": "audio/wav"}).json()
        self.assertEqual((r["action"], r["command"], r["route"]), ("act", "what's next?", "whisper-local"))
        b.org.router = Router(routes, {"whisper_local": lambda route, p: Transcript("lunch at one", 0.9, "w")})
        r = b.c.post("/api/v1/live/wake/listen", content=pcm_to_wav(say()),
                     headers={"X-CSRF": b.token}).json()
        self.assertEqual(r["action"], "ignore")

    def test_voice_status_lists_fallbacks(self):
        r = self.b.c.get("/api/v1/live/voice/status").json()
        self.assertIn("ears", r)
        self.assertEqual(r["voices"][-1]["route"], "browser")


if __name__ == "__main__":
    unittest.main()
