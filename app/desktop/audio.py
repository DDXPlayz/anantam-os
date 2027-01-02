"""Microphone input and the cheap energy gate that keeps idle listening near zero CPU.

The wake engine only runs while someone is speaking: a running noise floor decides when a phrase starts and ends.
16 kHz mono 16-bit, 20 ms frames. Audio stays in memory and is never written to disk.
"""
from __future__ import annotations

import array
import contextlib
import math
import queue
import threading
import time
from collections import deque

RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2


def rms(frame: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(frame[: len(frame) - len(frame) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class Segmenter:
    """Splits the stream into phrases. feed(frame) -> list of ("start", [preroll frames]) | ("frame", f) | ("end",)."""

    def __init__(self, endpoint_ms: int = 700, min_rms: float = 300.0, ratio: float = 3.0,
                 start_frames: int = 3, preroll_ms: int = 300, max_ms: int = 15000):
        self.endpoint = max(1, endpoint_ms // FRAME_MS)
        self.min_rms, self.ratio, self.start_frames = min_rms, ratio, start_frames
        self.max_frames = max_ms // FRAME_MS
        self.floor = min_rms / ratio
        self.preroll: deque[bytes] = deque(maxlen=max(start_frames, preroll_ms // FRAME_MS))
        self.speaking = False
        self._loud = self._quiet = self._len = 0
        self.level = 0.0

    @property
    def threshold(self) -> float:
        return max(self.min_rms, self.floor * self.ratio)

    def feed(self, frame: bytes) -> list:
        level = self.level = rms(frame)
        out: list = []
        if not self.speaking:
            self.preroll.append(frame)
            if level >= self.threshold:
                self._loud += 1
                if self._loud >= self.start_frames:
                    self.speaking, self._quiet, self._len = True, 0, len(self.preroll)
                    out.append(("start", list(self.preroll)))
                    self.preroll.clear()
            else:
                self._loud = 0
                self.floor = 0.95 * self.floor + 0.05 * level     # learn the room only while it is quiet
            return out
        out.append(("frame", frame))
        self._len += 1
        self._quiet = self._quiet + 1 if level < self.threshold * 0.7 else 0
        if self._quiet >= self.endpoint or self._len >= self.max_frames:
            self.speaking, self._loud = False, 0
            out.append(("end",))
        return out


class MicSource:
    """The real microphone (sounddevice / PortAudio). stop() closes the device, so the system's mic light goes off."""

    SILENT_S = 5.0        # an open microphone delivers 50 frames a second, in a silent room too
    RETRY_S = 10.0

    def __init__(self, on_frame, device=None):
        self.on_frame, self.device = on_frame, device
        self._stream = None
        self._q: queue.Queue = queue.Queue(maxsize=500)
        self._wanted = False                    # the privacy switch: nothing reopens the device while this is off
        self._switch = threading.RLock()
        self._heard = self._tried = 0.0         # when the last frame came, and the last reopening (monotonic)

    @property
    def running(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        with self._switch:
            self._wanted = True
            self._open()

    def stop(self) -> None:
        with self._switch:
            self._wanted = False
            self._close()

    def revive(self) -> None:
        """Reopen a microphone that stopped delivering: the computer slept, or the headset it was on went away."""
        now = time.monotonic()
        if now - self._heard < self.SILENT_S or now - self._tried < self.RETRY_S:
            return
        with self._switch:
            if not self._wanted:
                return
            self._tried = now
            with contextlib.suppress(Exception):
                self._close()
            with contextlib.suppress(Exception):     # still no device: tried again in RETRY_S
                self._look_again()
                self._open()

    @staticmethod
    def _look_again() -> None:
        import sounddevice as sd
        sd._terminate()                      # PortAudio lists the devices once, when it starts
        sd._initialize()

    def _open(self) -> None:
        if self._stream is not None:
            return
        import sounddevice as sd     # PC-only dependency (requirements-desktop.txt)

        def callback(data, frames, when, status):     # noqa: ARG001 - PortAudio's signature
            self._heard = time.monotonic()
            with contextlib.suppress(queue.Full):        # drop audio rather than grow memory if we fall behind
                self._q.put_nowait(bytes(data))
        stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME_SAMPLES,
                                   device=self.device, callback=callback)
        stream.start()
        self._stream, self._heard = stream, time.monotonic()
        threading.Thread(target=self._pump, args=(stream,), daemon=True, name="arthur-mic").start()

    def _pump(self, stream) -> None:
        while self._stream is stream:
            try:
                frame = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            self.on_frame(frame)

    def _close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
        with contextlib.suppress(queue.Empty):
            while True:
                self._q.get_nowait()


def wav_bytes(pcm: bytes, rate: int = RATE) -> bytes:
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()
