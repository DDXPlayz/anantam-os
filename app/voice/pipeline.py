"""Turn-taking for the microphone (16 kHz PCM): keep the opening of a sentence, end it only after a real pause.

PreRollRingBuffer holds the last `pre_roll_ms` and puts it in front once speech starts, so first syllables survive.
UtteranceAccumulator needs `min_speech_ms` of speech to start and `endpoint_silence_ms` of silence to finish.
Used by the wake word engine (app/voice/wake_engine.py). Speaking goes through the router, not from here.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field


@dataclass
class VoiceConfig:
    sample_rate: int = 16000
    frame_ms: int = 20
    pre_roll_ms: int = 600
    min_speech_ms: int = 240
    endpoint_silence_ms: int = 1100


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
