"""Would Arthur hear his name in this recording? Runs the desktop app's own offline listening on a WAV file.

    python -m tools.wake_file models/vosk-model-small-en-in-0.4 recording.wav      (16 kHz, mono, 16-bit)

Needs only requirements-desktop.txt. Exit 0 when the name was heard well enough to act on or to ask about.
"""
from __future__ import annotations

import sys
import wave

from app.desktop.audio import FRAME_BYTES, FRAME_SAMPLES, RATE
from app.desktop.service import DEFAULTS, WakeService
from app.desktop.wake_api import load_detector, make_gate


def listen(detector, pcm: bytes) -> dict | None:
    """Feed the recording through the wake service as the microphone would; the best hit, or None."""
    svc = WakeService(dict(DEFAULTS), detector, "file", gate=make_gate(DEFAULTS["act_at"], DEFAULTS["confirm_at"],
                                                                      detector=detector))
    best: dict | None = None
    quiet = bytes(FRAME_BYTES) * 60
    for i in range(0, len(pcm := quiet + pcm + quiet), FRAME_BYTES):
        svc.process(pcm[i:i + FRAME_BYTES].ljust(FRAME_BYTES, b"\0"))
        if svc.last_hit and (best is None or svc.last_hit["confidence"] > best["confidence"]):
            best = svc.last_hit
    return best


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 1
    with wave.open(argv[1], "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
            print(f"Need {RATE} Hz, mono, 16-bit ({FRAME_SAMPLES} samples a frame).")
            return 1
        pcm = w.readframes(w.getnframes())
    detector, engine = load_detector("arthur", argv[0])
    hit = listen(detector, pcm)
    print(f"engine {engine}: {hit or 'the name was not heard'}")
    return 0 if hit and hit["confidence"] >= DEFAULTS["confirm_at"] else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
