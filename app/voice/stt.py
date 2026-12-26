"""Speech to text for A.R.T.H.U.R.'s ears, with a confidence the wake check can trust (ADR-0013).

Order: the local faster-whisper server on the founder's PC (router route `whisper-local`, capability
`transcribe_scored`) gives text plus Whisper's own confidence. When it isn't running, any other permitted
`transcribe` route (Groq Whisper, for example) gives text without a confidence; the wake check then treats the
confidence as unknown and asks before acting. Every call goes through the router.
"""
from __future__ import annotations

import io
import math
import os
import wave
from dataclasses import dataclass

SAMPLE_RATE = 16000


@dataclass(frozen=True)
class Transcript:
    text: str
    confidence: float | None        # 0..1, None when the engine gives no score
    engine: str = ""
    no_speech: float | None = None  # Whisper's "this was not speech" probability, when known


def pcm_to_wav(pcm16_mono: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm16_mono)
    return out.getvalue()


def wav_to_pcm(data: bytes) -> tuple[bytes, int]:
    """16-bit mono WAV bytes -> (PCM, sample rate). Raises ValueError for anything else."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise ValueError("send 16-bit mono WAV")
            return w.readframes(w.getnframes()), w.getframerate()
    except (wave.Error, EOFError) as exc:
        raise ValueError("not a WAV file") from exc


def transcript_from_verbose(body: dict, engine: str = "whisper") -> Transcript:
    """OpenAI-style verbose_json -> Transcript. Confidence is exp(mean avg_logprob) over segments, weighted by
    length and scaled down by the no-speech probability, so mumbles and noise score low."""
    text = str(body.get("text", "")).strip()
    segs = [s for s in body.get("segments") or [] if isinstance(s, dict)]
    if not segs:
        return Transcript(text, None, engine)
    total = weight = no_speech = 0.0
    for s in segs:
        w = max(len(str(s.get("text", "")).strip()), 1)
        lp = s.get("avg_logprob")
        if lp is None:
            continue
        total += w * float(lp)
        weight += w
        no_speech = max(no_speech, float(s.get("no_speech_prob") or 0.0))
    if not weight:
        return Transcript(text, None, engine)
    conf = math.exp(total / weight) * (1.0 - no_speech)
    return Transcript(text, round(max(0.0, min(1.0, conf)), 3), engine, round(no_speech, 3))


def local_only(env=None) -> bool:
    """VOICE_NOTES_LOCAL=1: recordings are heard only by Whisper on Anantam's own machine, never by a cloud
    provider, because a voice note may mention children and nobody can know that before listening to it."""
    return (os.environ if env is None else env).get("VOICE_NOTES_LOCAL") == "1"


def local_ears(router, sensitivity, priority) -> bool:
    """Whether local Whisper can listen now. "transcribe_scored" must be offered by it alone, so that a call for it
    can't end up at a cloud provider; if another route ever offers it, local-only listening stops instead."""
    offers = {r.provider for r in router.routes.values() if "transcribe_scored" in r.capabilities}
    return offers == {"whisper_local"} and bool(router.candidates("transcribe_scored", sensitivity, priority))


def hear(router, audio: bytes, filename: str, *, env=None) -> tuple[str, str]:
    """A recorded message as text, and what to tell the person when there is none."""
    from app.core.facts import Sensitivity
    from app.router.policy import CallResult, Priority
    payload, now = {"audio": audio, "filename": filename}, Priority.INTERACTIVE
    if local_only(env):
        res = router.call("transcribe_scored", Sensitivity.CONFIDENTIAL, payload, priority=now) \
            if local_ears(router, Sensitivity.CONFIDENTIAL, now) else None
        if not isinstance(res, CallResult):
            return "", ("Voice notes stay on your own computer, and the listening service there isn't answering. "
                        "Could you type it for now?")
    else:
        res = router.call("transcribe", Sensitivity.CONFIDENTIAL, payload, priority=now)
    text = res.output.strip() if isinstance(res, CallResult) and isinstance(res.output, str) else ""
    return text, "" if text else "I couldn't make out that recording. Could you say it again or type it?"


class RouterTranscriber:
    """callable(pcm) -> Transcript | None. Local scored Whisper first, then any text-only route."""

    def __init__(self, router, *, language: str | None = "en", prompt: str = "Arthur") -> None:
        self.router = router
        self.language = language
        self.prompt = prompt
        self.last_route = ""

    def __call__(self, pcm16_mono: bytes, sample_rate: int = SAMPLE_RATE) -> Transcript | None:
        from app.core.facts import Sensitivity
        from app.router.policy import CallResult, Priority
        payload = {"audio": pcm_to_wav(pcm16_mono, sample_rate), "filename": "wake.wav", "prompt": self.prompt}
        if self.language:
            payload["language"] = self.language
        only_here = local_only()
        C, now = Sensitivity.CONFIDENTIAL, Priority.INTERACTIVE

        def ready(cap: str) -> bool:        # check first: a wake check that can't run must not queue work
            return bool(self.router.candidates(cap, C, now))

        if local_ears(self.router, C, now) if only_here else ready("transcribe_scored"):
            res = self.router.call("transcribe_scored", C, {**payload, "scored": True}, priority=now)
            if isinstance(res, CallResult) and isinstance(res.output, Transcript):
                self.last_route = res.route
                return res.output
        res = self.router.call("transcribe", C, payload, priority=now) \
            if ready("transcribe") and not only_here else None
        if isinstance(res, CallResult):
            self.last_route = res.route
            return Transcript(str(res.output or "").strip(), None, res.route)
        self.last_route = ""
        return None
