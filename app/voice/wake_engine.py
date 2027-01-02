"""A.R.T.H.U.R.'s wake word, checked for confidence before anything happens (ADR-0013).

Two parts that any microphone owner (the desktop background app, a test, `python -m app.voice.wake_engine`)
plugs together:

  detector = create_detector("arthur", router=router)     # or transcriber=callable(pcm) -> Transcript
  gate = WakeGate(WakeSettings.from_prefs(prefs), detector=detector, log=WakeLog(path))
  for chunk in mic:                                         # 16 kHz, 16-bit mono PCM, any chunk size
      hit = detector.accept(chunk)
      if hit:
          action = gate.decide(hit, arthur_speaking=tts_playing)
          if action == "act":       handle(gate.last.command)
          elif action == "confirm": say(gate.last.say)       # "Did you call me?"; the next words answer it

Engines (`create_detector(engine="auto")`):
  * "openwakeword": an openWakeWord model trained on "Arthur" (Apache-2.0 code; the model file is yours),
    runs on the PC's CPU. When a transcriber is given it is the first of two stages: the utterance is then
    transcribed and the two scores are combined, so neither a sound-alike nor a mis-transcription acts alone.
  * "stt": no wake model yet: an energy gate finds speech, local Whisper transcribes it, and the name must be
    at the start or the end of what was said ("Arthur, ..." or "..., Arthur"), never in the middle.

The gate decides "act", "confirm" (ask "Did you call me?") or "ignore" from the combined confidence and the
founder's sensitivity setting, guards against self-hearing and repeated false triggers, and logs every score
(never the words, unless asked) so the thresholds can be tuned from real use.
"""
from __future__ import annotations

import array
import json
import math
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.pa.wake import ALIASES
from app.voice.pipeline import UtteranceAccumulator, VoiceConfig
from app.voice.stt import SAMPLE_RATE, Transcript

DEFAULT_MODEL_PATH = (r"D:\AI\models\wakeword\arthur.onnx" if os.name == "nt" else
                      str(Path(__file__).resolve().parents[2] / "models" / "wakeword" / "arthur.onnx"))
VERIFY_PROMPT = "Did you call me?"
SENSITIVITY = {"low": (0.88, 0.65), "normal": (0.80, 0.55), "high": (0.70, 0.45)}   # (act_at, confirm_at)
ACTIONS = ("act", "confirm", "ignore")

YES = {"yes", "yeah", "yep", "yup", "ya", "haan", "han", "ha", "haa", "ji", "sure", "correct", "right", "i did",
       "go ahead", "go on", "please", "ok", "okay", "yes i did", "yes please", "that was me", "it was me"}
NO = {"no", "nope", "nah", "nahi", "nahin", "na", "not you", "no i didnt", "i didnt", "never mind",
      "nevermind", "wrong", "not now", "sorry"}


class WakeEngineUnavailable(RuntimeError):
    """No wake engine can run here: no wake model file and no way to transcribe."""


@dataclass
class WakeHit:
    phrase: str                      # "arthur", or "" for a follow-up reply that needs no name
    confidence: float                # 0..1, the combined score the gate judges
    engine: str
    transcript: str = ""             # what was said besides the name (the command), if known
    wake_score: float | None = None  # the wake model's own peak score
    stt_confidence: float | None = None
    position: str = ""               # "start", "end", "only", "followup", or "" when unknown (model only)
    duration_ms: int = 0
    rms: float = 0.0


# -- the name in a transcript -------------------------------------------------------------------------------

def _name_regex(phrase: str, aliases: tuple[str, ...]) -> str:
    letters = [c for c in phrase.lower() if c.isalpha()] or list("arthur")
    exact = r"\.?\s?".join(re.escape(c) for c in letters) + r"\.?"
    return rf"(?P<exact>{exact})|(?P<alias>{'|'.join(re.escape(a) for a in aliases)})"


def find_name(text: str, phrase: str = "arthur", aliases: tuple[str, ...] = ALIASES) -> tuple[str, str, float]:
    """Where the name sits in what was said: (position, the rest, match quality).

    position is "start", "end", "only" or "" (absent, or only in the middle: "I told Arthur yesterday" is
    talking about him, not to him). Quality is 1.0 for the name itself, 0.85 for a common mishearing."""
    t = " ".join((text or "").split())
    name = _name_regex(phrase, tuple(aliases))
    greet = r"(?:(?:hey|hi|hello|ok|okay|oye|arre|yo)[\s,]+)?"
    m = re.match(rf"^\s*{greet}(?:{name})(?![a-z])[\s,:;!?.\-]*", t, re.I)
    if m:
        rest = t[m.end():].strip()
        return ("start" if rest else "only"), rest, (1.0 if m.group("exact") else 0.85)
    m = re.search(rf"[\s,]+{greet}(?:{name})[\s.!?,]*$", t, re.I)
    if m:
        return "end", t[:m.start()].strip(" ,"), (1.0 if m.group("exact") else 0.85)
    return "", t, 0.0


def yes_or_no(text: str) -> str:
    words = re.sub(r"[^a-z\s]", "", (text or "").lower().replace("'", "")).split()
    clean = " ".join(words)
    if not clean:
        return ""
    if clean in NO or words[0] in {"no", "nope", "nah", "nahi", "nahin"}:
        return "no"
    if clean in YES or words[0] in {"yes", "yeah", "yep", "yup", "haan"}:
        return "yes"
    return ""


def fuse(wake_score: float | None, stt_conf: float | None, name_quality: float, *,
         unknown_stt: float = 0.6) -> float:
    """One confidence from the two stages. Without a model, the transcript decides; without a transcript, the
    model does; with both, they are blended and a transcript that lacks the name caps the result."""
    stt = (unknown_stt if stt_conf is None else stt_conf) * name_quality
    if wake_score is None:
        return round(stt, 3)
    if name_quality == 0.0:
        return round(min(wake_score, 1.0) * 0.6, 3)          # the words don't contain the name: doubt it
    return round(0.55 * wake_score + 0.45 * stt, 3)


# -- detectors -----------------------------------------------------------------------------------------------

def _rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return math.sqrt(sum(x * x for x in a) / len(a)) if a else 0.0


class EnergyVAD:
    """A cheap speech gate: louder than both a floor and three times the room's running noise level."""

    def __init__(self, min_rms: float = 300.0, ratio: float = 3.0) -> None:
        self.min_rms = min_rms
        self.ratio = ratio
        self.noise = min_rms / ratio

    def __call__(self, frame: bytes) -> tuple[bool, float]:
        level = _rms(frame)
        speech = level >= max(self.min_rms, self.noise * self.ratio)
        if not speech:
            self.noise = 0.95 * self.noise + 0.05 * max(level, 1.0)
        return speech, level


class WakeDetector:
    """Feed 16 kHz 16-bit mono PCM; get a WakeHit when someone finished saying something addressed to Arthur."""

    sample_rate = SAMPLE_RATE
    engine = "base"

    def __init__(self, phrase: str = "arthur", *, transcriber: Callable[[bytes], Transcript | None] | None = None,
                 aliases: tuple[str, ...] = ALIASES, min_rms: float = 300.0, endpoint_silence_ms: int = 700,
                 max_utterance_ms: int = 12000, unknown_stt_confidence: float = 0.6,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.phrase = phrase.lower().strip() or "arthur"
        self.transcriber = transcriber
        self.aliases = tuple(aliases)
        self.unknown_stt = unknown_stt_confidence
        self.max_utterance_ms = max_utterance_ms
        self.clock = clock
        self.config = VoiceConfig(min_speech_ms=200, endpoint_silence_ms=endpoint_silence_ms, pre_roll_ms=500)
        self.frame_bytes = self.sample_rate * self.config.frame_ms // 1000 * 2
        self.vad = EnergyVAD(min_rms)
        self.last_check: dict = {}       # what the last finished utterance scored, hit or not (for tuning)
        self.reset()

    # The app (or the gate) opens a window in which the next words need no name: Arthur's follow-up after a
    # reply, or the answer to "Did you call me?".
    def follow_up(self, seconds: float) -> None:
        self._follow_until = self.clock() + max(0.0, seconds)

    @property
    def listening(self) -> bool:
        """True while speech that may be for Arthur is being heard (show "listening" in the notch)."""
        return self._acc._in_speech and (self._peak >= self._trigger_at() or self._in_follow_up())

    def reset(self) -> None:
        self._acc = UtteranceAccumulator(self.config)
        self._buf = b""
        self._levels: list[float] = []
        self._utt_ms = 0
        self._peak = 0.0
        self._follow_until = 0.0

    def accept(self, pcm16_mono: bytes) -> WakeHit | None:
        self._buf += pcm16_mono
        self._feed_model(pcm16_mono)
        hit = None
        while len(self._buf) >= self.frame_bytes:
            frame, self._buf = self._buf[: self.frame_bytes], self._buf[self.frame_bytes:]
            speech, level = self.vad(frame)
            if self._acc._in_speech or speech:
                self._levels.append(level)
            utt = self._acc.push_frame(frame, speech)
            if self._acc._in_speech:
                self._utt_ms += self.config.frame_ms
                if self._utt_ms >= self.max_utterance_ms:      # a long monologue: judge what we have
                    utt = b"".join(self._acc._speech_frames)
                    self._acc.reset()
            if utt is not None:
                hit = self._finish(utt) or hit
                self._levels, self._utt_ms, self._peak = [], 0, 0.0
            elif not self._acc._in_speech and not speech:
                self._levels = []
        return hit

    # -- hooks ---------------------------------------------------------------------------------------------
    def _feed_model(self, pcm: bytes) -> None:
        pass

    def _trigger_at(self) -> float:
        return 0.0

    def _in_follow_up(self) -> bool:
        return self.clock() <= self._follow_until

    def _finish(self, utt: bytes) -> WakeHit | None:
        raise NotImplementedError

    def _stats(self, utt: bytes) -> tuple[int, float]:
        ms = len(utt) // 2 * 1000 // self.sample_rate
        speech = [x for x in self._levels if x >= self.vad.min_rms] or self._levels or [0.0]
        return ms, round(sum(speech) / len(speech), 1)

    def _transcribe(self, utt: bytes) -> Transcript | None:
        if self.transcriber is None:
            return None
        try:
            return self.transcriber(utt)
        except Exception as exc:  # a transcriber failure must never kill the mic loop
            self.last_check = {"error": type(exc).__name__}
            return None

    def _follow_up_hit(self, utt: bytes) -> WakeHit | None:
        ms, level = self._stats(utt)
        t = self._transcribe(utt)
        self._follow_until = 0.0
        if t is None or not t.text.strip():
            self.last_check = {"followup": True, "heard": False}
            return None
        pos, rest, quality = find_name(t.text, self.phrase, self.aliases)
        conf = (self.unknown_stt if t.confidence is None else t.confidence)
        self.last_check = {"followup": True, "stt_confidence": t.confidence}
        return WakeHit(self.phrase if pos else "", round(conf, 3), f"{self.engine}+{t.engine}".strip("+"),
                       rest if pos else t.text.strip(), None, t.confidence, "followup", ms, level)


class TranscriptWakeDetector(WakeDetector):
    """No wake model: every utterance is transcribed locally and must start or end with the name."""

    engine = "stt"

    def __init__(self, phrase: str = "arthur", *, transcriber, **kw) -> None:
        if transcriber is None:
            raise WakeEngineUnavailable("the transcript wake check needs a transcriber")
        super().__init__(phrase, transcriber=transcriber, **kw)

    def _finish(self, utt: bytes) -> WakeHit | None:
        if self._in_follow_up():
            return self._follow_up_hit(utt)
        ms, level = self._stats(utt)
        t = self._transcribe(utt)
        if t is None:
            self.last_check = self.last_check if "error" in self.last_check else {"heard": False}
            return None
        pos, rest, quality = find_name(t.text, self.phrase, self.aliases)
        conf = fuse(None, t.confidence, quality, unknown_stt=self.unknown_stt)
        self.last_check = {"position": pos, "stt_confidence": t.confidence, "confidence": conf, "ms": ms}
        if not pos:
            return None
        return WakeHit(self.phrase, conf, f"stt:{t.engine}", rest, None, t.confidence, pos, ms, level)


class OpenWakeWordDetector(WakeDetector):
    """openWakeWord scores every 80 ms; an utterance whose peak passes `trigger_at` is a candidate, which the
    transcriber (when given) then checks for the name. `model` may be injected (tests, a shared instance)."""

    engine = "openwakeword"
    CHUNK = 1280                         # samples: the 80 ms frame openWakeWord expects

    def __init__(self, phrase: str = "arthur", *, model_path: str | None = None, model=None,
                 trigger_at: float = 0.3, **kw) -> None:
        if model is None:
            model = _load_openwakeword(model_path or os.environ.get("WAKE_MODEL_PATH") or DEFAULT_MODEL_PATH)
        self.model = model
        self.trigger_at = trigger_at
        self._chunk = b""
        super().__init__(phrase, **kw)

    def reset(self) -> None:
        super().reset()
        self._chunk = b""
        if hasattr(self.model, "reset"):
            self.model.reset()

    def _trigger_at(self) -> float:
        return self.trigger_at

    def _feed_model(self, pcm: bytes) -> None:
        import numpy as np
        self._chunk += pcm
        size = self.CHUNK * 2
        while len(self._chunk) >= size:
            piece, self._chunk = self._chunk[:size], self._chunk[size:]
            scores = self.model.predict(np.frombuffer(piece, dtype=np.int16))
            if scores:
                self._peak = max(self._peak, float(max(scores.values())))

    def _finish(self, utt: bytes) -> WakeHit | None:
        if self._in_follow_up():
            return self._follow_up_hit(utt)
        peak = round(self._peak, 3)
        ms, level = self._stats(utt)
        self.last_check = {"wake_score": peak, "ms": ms}
        if peak < self.trigger_at:
            return None                                  # not even a candidate: no transcription, no cost
        if hasattr(self.model, "reset"):
            self.model.reset()                           # one utterance, one hit
        if self.transcriber is None:
            return WakeHit(self.phrase, peak, self.engine, "", peak, None, "", ms, level)
        t = self._transcribe(utt)
        if t is None:                                    # transcriber down: the model alone, flagged as such
            return WakeHit(self.phrase, round(peak * 0.9, 3), self.engine, "", peak, None, "", ms, level)
        pos, rest, quality = find_name(t.text, self.phrase, self.aliases)
        conf = fuse(peak, t.confidence, quality, unknown_stt=self.unknown_stt)
        self.last_check.update({"position": pos, "stt_confidence": t.confidence, "confidence": conf})
        return WakeHit(self.phrase, conf, f"{self.engine}+{t.engine}", rest if pos else "", peak,
                       t.confidence, pos or "", ms, level)


def _load_openwakeword(path: str):
    try:
        from openwakeword.model import Model
    except ImportError as exc:
        raise WakeEngineUnavailable("openwakeword is not installed (pip install -r requirements-voice.txt)") \
            from exc
    if not Path(path).exists():
        raise WakeEngineUnavailable(f"no wake model at {path} (see scripts/voice/README.md)")
    framework = "onnx" if path.endswith(".onnx") else "tflite"
    try:
        return Model(wakeword_models=[path], inference_framework=framework)
    except Exception as exc:  # missing feature models, a bad file
        raise WakeEngineUnavailable(f"openwakeword could not load {path}: {type(exc).__name__}") from exc


def create_detector(phrase: str = "arthur", *, engine: str = "auto", transcriber=None, router=None,
                    model_path: str | None = None, model=None, **opts) -> WakeDetector:
    """The best detector this machine can run. engine: "auto", "openwakeword" or "stt".

    auto: openWakeWord (+ the transcriber as a second stage) when a model loads, else the transcript check.
    Raises WakeEngineUnavailable when nothing can run, so a caller can fall back to its own engine."""
    if transcriber is None and router is not None:
        from app.voice.stt import RouterTranscriber
        transcriber = RouterTranscriber(router, prompt=phrase.title())
    if engine in ("auto", "openwakeword"):
        try:
            return OpenWakeWordDetector(phrase, model_path=model_path, model=model, transcriber=transcriber,
                                        **opts)
        except WakeEngineUnavailable:
            if engine == "openwakeword" or transcriber is None:
                raise
    if engine not in ("auto", "stt", "openwakeword"):
        raise ValueError(f"unknown wake engine {engine!r}")
    return TranscriptWakeDetector(phrase, transcriber=transcriber, **opts)


# -- the gate ------------------------------------------------------------------------------------------------

@dataclass
class WakeSettings:
    sensitivity: str = "normal"            # low (fewer false wakes), normal, high (wakes more easily)
    act_at: float | None = None            # overrides the sensitivity's numbers when set
    confirm_at: float | None = None
    confirm_window_s: float = 2.0          # a second hit this soon turns "confirm" into "act"
    answer_window_s: float = 10.0          # how long "Did you call me?" waits for yes or no
    cooldown_s: float = 1.5                # after acting, ignore new wakes this long (echoes, double fires)
    speaking_margin: float = 0.10          # while Arthur talks, a wake must clear act_at by this much
    min_duration_ms: int = 250             # shorter than this is a click or a cough
    adapt_after: int = 3                   # this many "no"s within adapt_window_s raise both thresholds...
    adapt_step: float = 0.03               # ...by this much for each extra "no"...
    adapt_max: float = 0.09                # ...up to this much
    adapt_window_s: float = 600.0
    log_text: bool = False                 # keep the words in the score log (off: scores only)

    def base(self) -> tuple[float, float]:
        act, confirm = SENSITIVITY.get(self.sensitivity, SENSITIVITY["normal"])
        act = act if self.act_at is None else self.act_at
        confirm = confirm if self.confirm_at is None else self.confirm_at
        return round(act, 3), round(min(confirm, act), 3)

    @classmethod
    def from_prefs(cls, prefs: dict | None) -> WakeSettings:
        p = prefs or {}
        s = cls(sensitivity=p.get("wakeSensitivity") if p.get("wakeSensitivity") in SENSITIVITY else "normal")
        if isinstance(p.get("wakeActAt"), (int, float)) and p["wakeActAt"] > 0:
            s.act_at = float(p["wakeActAt"])
        if isinstance(p.get("wakeConfirmAt"), (int, float)) and p["wakeConfirmAt"] > 0:
            s.confirm_at = float(p["wakeConfirmAt"])
        s.log_text = p.get("wakeLogText") is True
        return s


@dataclass
class Decision:
    action: str
    reason: str
    confidence: float = 0.0
    act_at: float = 0.0
    confirm_at: float = 0.0
    command: str = ""          # what to do when action == "act" (may come from the hit that was confirmed)
    say: str = ""              # what Arthur should say now, if anything
    hit: WakeHit | None = None


class WakeLog:
    """Scores of every wake decision, one JSON line each, for tuning. Capped; scores only unless asked."""

    def __init__(self, path: str | Path | None, *, keep: int = 5000) -> None:
        self.path = Path(path) if path else None
        self.keep = keep
        self.lock = threading.Lock()
        self.memory: deque[dict] = deque(maxlen=500)

    def write(self, entry: dict) -> None:
        with self.lock:
            self.memory.append(entry)
            if not self.path:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
            if self.path.stat().st_size > self.keep * 400:          # trim to the newest `keep` lines
                lines = self.path.read_text(encoding="utf-8").splitlines()[-self.keep:]
                self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def recent(self, limit: int = 100) -> list[dict]:
        if self.path and self.path.exists():
            lines = self.path.read_text(encoding="utf-8").splitlines()[-limit:]
            out = []
            for line in lines:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
            return out
        return list(self.memory)[-limit:]


class WakeGate:
    def __init__(self, settings: WakeSettings | None = None, *, log: WakeLog | None = None, detector=None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.settings = settings or WakeSettings()
        self.log = log or WakeLog(None)
        self.detector = detector
        self.clock = clock
        self.pending: tuple[float, WakeHit] | None = None
        self.last_act = -1e9
        self.declines: deque[float] = deque()
        self.last = Decision("ignore", "nothing yet")
        self.lock = threading.Lock()

    def thresholds(self) -> tuple[float, float]:
        act, confirm = self.settings.base()
        bump = self.raised()
        return round(min(act + bump, 0.99), 3), round(min(confirm + bump, 0.98), 3)

    def raised(self) -> float:
        s, now = self.settings, self.clock()
        while self.declines and now - self.declines[0] > s.adapt_window_s:
            self.declines.popleft()
        extra = len(self.declines) - s.adapt_after + 1
        return round(min(s.adapt_max, s.adapt_step * extra), 3) if extra > 0 else 0.0

    def decide(self, hit: WakeHit | None, *, arthur_speaking: bool = False) -> str:
        with self.lock:
            d = self._decide(hit, arthur_speaking)
            self.last = d
            if d.action == "act":
                self.last_act = self.clock()
            if hit is not None:
                self._log(d, arthur_speaking)
            return d.action

    def answer(self, text: str) -> str:
        """The answer to "Did you call me?" when it arrives as text (typed, or another engine's transcript)."""
        return self.decide(WakeHit("", 1.0, "answer", text, position="followup"))

    # -- the rules ------------------------------------------------------------------------------------------
    def _decide(self, hit: WakeHit | None, speaking: bool) -> Decision:
        act, confirm = self.thresholds()
        if hit is None:
            return Decision("ignore", "no hit", 0.0, act, confirm)
        now, s = self.clock(), self.settings
        D = lambda a, r, cmd="", say="": Decision(a, r, hit.confidence, act, confirm, cmd, say, hit)  # noqa: E731

        if self.pending and now - self.pending[0] > s.answer_window_s:
            self.pending = None                                    # nobody answered: it wasn't for us
        if self.pending:
            at, first = self.pending
            if hit.position == "followup":
                answer = yes_or_no(hit.transcript)
                if answer == "yes":
                    self.pending = None
                    if self.declines:
                        self.declines.popleft()
                    return D("act", "confirmed by the founder", first.transcript)
                if answer == "no":
                    self.pending = None
                    self.declines.append(now)
                    return D("ignore", "founder said it was not for Arthur", say="Okay.")
                if hit.confidence >= confirm and hit.transcript.strip():
                    self.pending = None                            # they just carried on talking to us
                    return D("act", "confirmed by speaking again", hit.transcript)
                return D("ignore", "unclear answer to the check")
            if now - at <= s.confirm_window_s and hit.confidence >= confirm:
                self.pending = None
                return D("act", "named twice", hit.transcript or first.transcript)
            self.pending = None                                    # a fresh wake: judge it on its own

        if hit.position == "followup":
            if yes_or_no(hit.transcript) and len(hit.transcript.split()) <= 3:
                return D("ignore", "a yes or no with no question open")
            need = act if speaking else confirm
            if hit.confidence >= need and hit.transcript.strip():
                return D("act", "follow-up", hit.transcript)
            return D("ignore", "follow-up too unsure")
        if 0 < hit.duration_ms < s.min_duration_ms:
            return D("ignore", "too short")
        if now - self.last_act < s.cooldown_s:
            return D("ignore", "cooldown")
        if speaking:                                               # Arthur may be hearing himself
            if hit.confidence >= min(act + s.speaking_margin, 0.99) and hit.position in ("start", "only", ""):
                return D("act", "barge-in", hit.transcript)
            return D("ignore", "self-hearing guard")
        if hit.confidence >= act:
            return D("act", "confident", hit.transcript)
        if hit.confidence >= confirm:
            self.pending = (now, hit)
            if self.detector is not None and hasattr(self.detector, "follow_up"):
                self.detector.follow_up(s.answer_window_s)
            return D("confirm", "unsure: asking", say=VERIFY_PROMPT)
        return D("ignore", "low confidence")

    def _log(self, d: Decision, speaking: bool) -> None:
        h = d.hit
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "action": d.action,
                 "reason": d.reason, "confidence": h.confidence, "wake_score": h.wake_score,
                 "stt_confidence": h.stt_confidence, "engine": h.engine, "position": h.position,
                 "duration_ms": h.duration_ms, "rms": h.rms, "act_at": d.act_at, "confirm_at": d.confirm_at,
                 "sensitivity": self.settings.sensitivity, "raised": self.raised(), "arthur_speaking": speaking,
                 "words": len(h.transcript.split())}
        if self.settings.log_text:
            entry["text"] = h.transcript[:200]
        self.log.write(entry)


def tuning_report(entries: list[dict], settings: WakeSettings | None = None) -> dict:
    """What the score log says about the thresholds, in plain words, with a suggested sensitivity."""
    settings = settings or WakeSettings()
    count = {a: 0 for a in ACTIONS}
    for e in entries:
        count[e.get("action", "ignore")] = count.get(e.get("action", "ignore"), 0) + 1
    said_no = sum(1 for e in entries if "not for Arthur" in str(e.get("reason", "")))
    said_yes = sum(1 for e in entries if str(e.get("reason", "")).startswith("confirmed"))
    near = [e["confidence"] for e in entries if e.get("reason") == "low confidence"
            and isinstance(e.get("confidence"), (int, float))]
    acted = sorted(e["confidence"] for e in entries if e.get("action") == "act" and e.get("wake_score") is not None
                   or (e.get("action") == "act" and e.get("position") in ("start", "end", "only")))
    order = ["low", "normal", "high"]
    current = settings.sensitivity if settings.sensitivity in order else "normal"
    i = order.index(current)
    if said_no >= 3 and said_no > said_yes:
        suggest, why = order[max(i - 1, 0)], f"you said 'no' to {said_no} checks: wake less easily"
    elif said_yes >= 3 and said_no == 0:
        suggest, why = order[min(i + 1, 2)], f"you said 'yes' to {said_yes} checks: wake more easily"
    else:
        suggest, why = current, "no change needed yet"
    return {"decisions": len(entries), "counts": count, "said_yes": said_yes, "said_no": said_no,
            "near_misses": len(near), "lowest_acted": acted[0] if acted else None,
            "sensitivity": current, "suggest": suggest, "why": why}


# -- command line: check the setup, try a WAV file, or listen on the mic -------------------------------------

def doctor(env: dict[str, str] | None = None) -> list[tuple[str, bool, str]]:
    """What can run on this machine, and what falls back to what."""
    env = dict(os.environ) if env is None else env
    rows = []
    try:
        import openwakeword  # noqa: F401
        has_oww = True
    except ImportError:
        has_oww = False
    path = env.get("WAKE_MODEL_PATH") or DEFAULT_MODEL_PATH
    rows.append(("openwakeword installed", has_oww, "pip install -r requirements-voice.txt"))
    rows.append(("wake model file", Path(path).exists(), path))
    from app.router.adapters import LOCAL_SPEECH, LOCAL_WHISPER_ENV, is_private_url
    for label, key in [("local Whisper (ears)", LOCAL_WHISPER_ENV)] + [
            (f"{p} voice", k) for p, k in LOCAL_SPEECH.items()]:
        url = env.get(key, "")
        ok, note = bool(url) and is_private_url(url), f"{key}={'set' if url else 'not set'}"
        if ok:
            try:
                import httpx
                httpx.get(url.rstrip("/") + ("/health" if key == LOCAL_WHISPER_ENV else "/"), timeout=3)
                note += ", answering"
            except Exception:
                ok, note = False, note + ", not answering"
        rows.append((label, ok, note))
    try:
        import sounddevice  # noqa: F401
        rows.append(("microphone library", True, "sounddevice"))
    except ImportError:
        rows.append(("microphone library", False, "pip install sounddevice (only for `listen`)"))
    return rows


def _cli_router():
    from app.config import Settings
    from app.envfile import load_env_file
    from app.router.adapters import build_router
    load_env_file()
    return build_router(Settings())


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="A.R.T.H.U.R.'s wake word check")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="what runs here and what falls back")
    f = sub.add_parser("file", help="run a 16 kHz mono WAV through the wake check")
    f.add_argument("wav")
    li = sub.add_parser("listen", help="listen on the microphone and print every decision (Ctrl+C stops)")
    for q in (f, li):
        q.add_argument("--engine", default="auto", choices=["auto", "openwakeword", "stt"])
        q.add_argument("--sensitivity", default="normal", choices=list(SENSITIVITY))
        q.add_argument("--log", default="data/voice/wake-log.jsonl")
    args = p.parse_args(argv)
    if args.cmd == "doctor":
        from app.envfile import load_env_file
        load_env_file()
        for label, ok, note in doctor():
            print(f"{'OK ' if ok else '-- '} {label:24} {note}")
        return 0
    detector = create_detector(engine=args.engine, router=_cli_router())
    gate = WakeGate(WakeSettings(sensitivity=args.sensitivity), detector=detector, log=WakeLog(args.log))
    print(f"engine: {detector.engine}; thresholds act/confirm: {gate.thresholds()}")

    def show(hit):
        action = gate.decide(hit)
        d = gate.last
        print(f"{action:7} conf={hit.confidence:.2f} wake={hit.wake_score} stt={hit.stt_confidence} "
              f"pos={hit.position or '-'} ({d.reason}) {d.say or d.command}")

    if args.cmd == "file":
        from app.voice.stt import wav_to_pcm
        pcm, rate = wav_to_pcm(Path(args.wav).read_bytes())
        if rate != SAMPLE_RATE:
            print("Send a 16 kHz WAV.")
            return 2
        for i in range(0, len(pcm) + 32000, 3200):
            chunk = pcm[i:i + 3200] or b"\x00" * 3200          # trailing silence ends the last utterance
            if hit := detector.accept(chunk):
                show(hit)
        return 0
    import sounddevice as sd
    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=1280) as stream:
        print("Listening. Say 'Arthur, ...'. Ctrl+C stops.")
        try:
            while True:
                data, _ = stream.read(1280)
                if hit := detector.accept(bytes(data)):
                    show(hit)
        except KeyboardInterrupt:
            return 0


__all__ = ["WakeHit", "WakeDetector", "OpenWakeWordDetector", "TranscriptWakeDetector", "WakeGate",
           "WakeSettings", "WakeLog", "Decision", "WakeEngineUnavailable", "create_detector", "find_name",
           "yes_or_no", "fuse", "tuning_report", "doctor", "VERIFY_PROMPT", "SENSITIVITY"]

if __name__ == "__main__":
    raise SystemExit(main())
