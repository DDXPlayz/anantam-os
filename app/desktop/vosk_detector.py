"""Fallback wake detector: Vosk (offline, Apache-2.0) with a grammar of only the wake word.

Used only when the voice thread's engine can't start. A small English model (~40 MB) is enough because the grammar
has one real word; everything else comes back as "[unk]". Vosk gives a per-word confidence, which is the score the
gate reads. Hits come at the end of a phrase, so `flush()` is called when the speaker pauses.
"""
from __future__ import annotations

import json

from app.desktop.wake_api import WakeHit


def parse_result(raw: str, phrase: str) -> WakeHit | None:
    """A Vosk JSON result -> a hit on the wake word, with what was said after it."""
    try:
        words = json.loads(raw or "{}").get("result") or []
    except ValueError:
        return None
    phrase = phrase.lower()
    for i, w in enumerate(words):
        if str(w.get("word", "")).lower() == phrase:
            rest = " ".join(str(x.get("word", "")) for x in words[i + 1:]).strip()
            return WakeHit(phrase=phrase, confidence=float(w.get("conf", 0.0)), engine="vosk", transcript=rest)
    return None


class VoskDetector:
    sample_rate = 16000
    engine = "vosk"

    def __init__(self, model_path: str, phrase: str = "arthur"):
        from vosk import KaldiRecognizer, Model, SetLogLevel   # imported here: optional, PC-only dependency
        SetLogLevel(-1)
        self.phrase = phrase.lower()
        self._model = Model(model_path)
        self._make = lambda: KaldiRecognizer(self._model, self.sample_rate,
                                             json.dumps([self.phrase, f"hey {self.phrase}", "[unk]"]))
        self.reset()

    def reset(self) -> None:
        self._rec = self._make()
        self._rec.SetWords(True)

    def accept(self, pcm16_mono: bytes):
        if self._rec.AcceptWaveform(pcm16_mono):
            return parse_result(self._rec.Result(), self.phrase)
        return None

    def flush(self):
        hit = parse_result(self._rec.FinalResult(), self.phrase)
        self.reset()
        return hit
