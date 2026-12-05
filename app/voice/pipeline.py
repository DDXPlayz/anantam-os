"""Local-first voice pipeline primitives for A.R.T.H.U.R. (from the 5 Dec redesign kit; ADR-0009).

Pure logic, no audio libraries and no AI calls. Not wired to a microphone yet: the command center does the same
turn-taking in the browser (app/dashboard/command_center/app.js mirrors classify_interruption). A self-hosted
speech engine, when one is added, goes behind the router like every other model.

Solves three core pain points in the legacy browser SpeechRecognition loop:
1. Clipped sentence openings -> PreRollRingBuffer retains the last `pre_roll_ms`
   of 16 kHz PCM audio and prepends it whenever VAD detects speech onset.
2. Premature first-syllable dispatch -> TurnStateMachine enforces configurable
   minimum speech duration, mid-sentence pause grace, and endpoint silence.
3. False interruptions -> BackchannelFilter ignores brief acknowledgements
   ("hmm", "okay", "right") while Arthur is speaking, while genuine speech
   immediately cancels the active TTS stream.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal, Protocol


DEFAULT_BACKCHANNELS = frozenset({
    "hmm", "hm", "uh huh", "uh-huh", "mm hmm", "mm-hmm",
    "okay", "ok", "right", "yeah", "yep", "got it", "sure",
})


@dataclass
class VoiceConfig:
    sample_rate: int = 16000
    frame_ms: int = 20
    pre_roll_ms: int = 600
    min_speech_ms: int = 240
    pause_grace_ms: int = 650
    endpoint_silence_ms: int = 1100
    backchannel_filter: bool = True


class PreRollRingBuffer:
    """Fixed-duration circular buffer of raw PCM audio frames."""

    def __init__(self, max_frames: int) -> None:
        if max_frames < 1:
            raise ValueError("max_frames must be >= 1")
        self._frames: deque[bytes] = deque(maxlen=max_frames)

    def push(self, frame: bytes) -> None:
        self._frames.append(frame)

    def drain(self) -> bytes:
        data = b"".join(self._frames)
        self._frames.clear()
        return data

    def __len__(self) -> int:
        return len(self._frames)


INTERRUPT_CUES = ("wait", "stop", "hold on", "actually", "cancel", "only", "skip", "arthur")
_WORDS = re.compile(r"[^a-z\s-]")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _WORDS.sub(" ", text.lower())).strip()


def classify_interruption(transcript: str, duration_ms: int = 1000, spoken: str = "",
                          backchannel_filter: bool = True) -> Literal["NOISE", "BACKCHANNEL", "ECHO", "BARGE_IN"]:
    """Speech heard while A.R.T.H.U.R. is talking: ignore it, or stop talking and listen?

    ECHO is the speakers picked up by the microphone: most of the words are ones it is saying right now.
    """
    norm = _norm(transcript)
    if (duration_ms < 200 and len(norm) < 3) or len(norm) < 3:
        return "NOISE"
    if backchannel_filter and norm in DEFAULT_BACKCHANNELS:
        return "BACKCHANNEL"
    words = norm.split()
    said = set(_norm(spoken).split())
    if said and sum(w in said for w in words) / len(words) >= 0.7:
        return "ECHO"
    if any(norm.startswith(c) or f" {c}" in norm for c in INTERRUPT_CUES):
        return "BARGE_IN"
    if len(words) >= 3 or duration_ms >= 380:
        return "BARGE_IN"
    return "BACKCHANNEL"


def is_backchannel(transcript: str, extra: frozenset[str] = DEFAULT_BACKCHANNELS) -> bool:
    return _norm(transcript) in extra


@dataclass
class UtteranceAccumulator:
    """Buffers speech frames with pre-roll and emits complete utterances only
    after `endpoint_silence_ms` of trailing silence following valid speech.
    """

    config: VoiceConfig = field(default_factory=VoiceConfig)
    _pre_roll: PreRollRingBuffer = field(init=False)
    _speech_frames: list[bytes] = field(default_factory=list, init=False)
    _in_speech: bool = field(default=False, init=False)
    _speech_ms: int = field(default=0, init=False)
    _silence_ms: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        max_frames = max(1, self.config.pre_roll_ms // self.config.frame_ms)
        self._pre_roll = PreRollRingBuffer(max_frames=max_frames)

    def push_frame(self, pcm_frame: bytes, is_speech: bool) -> bytes | None:
        """Feed one 20ms PCM frame + VAD boolean. Returns complete PCM utterance
        bytes only when the speaker finishes; returns None while still buffering.
        """
        if not self._in_speech:
            self._pre_roll.push(pcm_frame)
            if is_speech:
                self._speech_ms += self.config.frame_ms
                if self._speech_ms >= self.config.min_speech_ms:
                    self._in_speech = True
                    self._silence_ms = 0
                    self._speech_frames = [self._pre_roll.drain()]
            else:
                self._speech_ms = 0
            return None

        self._speech_frames.append(pcm_frame)
        if is_speech:
            self._silence_ms = 0
            return None

        self._silence_ms += self.config.frame_ms
        if self._silence_ms >= self.config.endpoint_silence_ms:
            utterance = b"".join(self._speech_frames)
            self.reset()
            return utterance
        return None

    def reset(self) -> None:
        self._speech_frames.clear()
        self._in_speech = False
        self._speech_ms = 0
        self._silence_ms = 0


class VoiceSynthesizer(Protocol):
    """A self-hosted speech engine (the kit suggests Kokoro-82M, Piper as fallback). None is wired yet."""

    async def stream_pcm(self, text: str, voice: str) -> AsyncIterator[bytes]:
        ...
