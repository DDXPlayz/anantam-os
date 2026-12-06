"""The one place the desktop app meets the wake engine.

The voice work owns detection and the confidence gate (app.voice.wake_engine):

    create_detector(phrase="arthur", **opts) -> WakeDetector   (raises WakeEngineUnavailable when it can't run)
    WakeDetector: sample_rate (16000), accept(pcm16_mono) -> WakeHit | None, reset()
    WakeHit: phrase, confidence (0..1), engine, transcript
    WakeGate(settings).decide(hit, arthur_speaking=False) -> "act" | "confirm" | "ignore"

Until that module is installed, this file supplies a gate with the same rules and an offline Vosk detector, so the
service and its tests run either way. Nothing here acts on a hit: the service asks the gate first, every time.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

ACT, CONFIRM, IGNORE = "act", "confirm", "ignore"


@dataclass
class WakeHit:
    phrase: str
    confidence: float
    engine: str
    transcript: str = ""


class WakeDetector(Protocol):
    sample_rate: int

    def accept(self, pcm16_mono: bytes): ...

    def reset(self) -> None: ...


class EngineUnavailable(RuntimeError):
    """No wake engine can run here (no model file, no speech-to-text)."""


class LocalGate:
    """Same rules as the voice thread's WakeGate: act at or above act_at; between confirm_at and act_at, act only on
    a second hit within confirm_window seconds; never while Arthur is speaking (his own voice from the speakers)."""

    def __init__(self, act_at: float = 0.80, confirm_at: float = 0.55, confirm_window: float = 2.0,
                 clock: Callable[[], float] = time.monotonic):
        if not 0 <= confirm_at <= act_at <= 1:
            raise ValueError("need 0 <= confirm_at <= act_at <= 1")
        self.act_at, self.confirm_at, self.confirm_window, self.clock = act_at, confirm_at, confirm_window, clock
        self._pending: float | None = None

    def decide(self, hit, arthur_speaking: bool = False) -> str:
        conf = float(getattr(hit, "confidence", 0.0) or 0.0)
        if arthur_speaking or conf < self.confirm_at:
            return IGNORE
        now = self.clock()
        if conf >= self.act_at or (self._pending is not None and now - self._pending <= self.confirm_window):
            self._pending = None
            return ACT
        self._pending = now
        return CONFIRM

    def answer_confirm(self, answer: str) -> str:
        """The founder answered "did you call me?" (from the notch's Yes button)."""
        yes = (answer or "").strip().lower() in {"yes", "y", "yeah", "haan", "ha"}
        if yes and self._pending is not None and self.clock() - self._pending <= 10:
            self._pending = None
            return ACT
        self._pending = None
        return IGNORE


def _engine_module():
    try:
        from app.voice import wake_engine
    except ImportError:
        return None
    return wake_engine


def make_gate(act_at: float = 0.80, confirm_at: float = 0.55, detector=None, log_path: str = ""):
    """The voice thread's WakeGate when it is installed (it logs every score and adapts after "no"s), else LocalGate
    with the same rules."""
    mod = _engine_module()
    gate_cls = getattr(mod, "WakeGate", None) if mod else None
    if gate_cls is not None:
        try:
            settings = mod.WakeSettings(act_at=act_at, confirm_at=confirm_at) if hasattr(mod, "WakeSettings") else None
            log = mod.WakeLog(log_path) if log_path and hasattr(mod, "WakeLog") else None
            return gate_cls(settings, log=log, detector=detector)
        except Exception as exc:  # noqa: BLE001 - an engine that can't start must not stop the app
            logging.getLogger("arthur.wake").warning("WakeGate failed (%s); using the local gate", exc)
    return LocalGate(act_at=act_at, confirm_at=confirm_at)


def load_detector(phrase: str = "arthur", vosk_model: str = "", **opts):
    """(detector, engine name). The voice thread's engine first, then Vosk; EngineUnavailable when neither runs."""
    mod = _engine_module()
    reasons = []
    if mod is not None and hasattr(mod, "create_detector"):
        if vosk_model and "transcriber" not in opts:
            try:     # local speech-to-text for the engine's name check: room audio never leaves the PC
                from app.desktop.vosk_detector import VoskTranscriber
                opts["transcriber"] = VoskTranscriber(vosk_model)
            except Exception as exc:  # noqa: BLE001
                reasons.append(f"vosk transcriber: {exc}")
        try:
            det = mod.create_detector(phrase=phrase, **opts)
            return det, getattr(det, "engine", "wake_engine")
        except Exception as exc:  # noqa: BLE001 - WakeEngineUnavailable or a missing model
            reasons.append(f"wake engine: {exc}")
    else:
        reasons.append("wake engine: app.voice.wake_engine is not installed yet")
    if vosk_model:
        try:
            from app.desktop.vosk_detector import VoskDetector
            return VoskDetector(vosk_model, phrase), "vosk"
        except Exception as exc:  # noqa: BLE001
            reasons.append(f"vosk: {exc}")
    raise EngineUnavailable("; ".join(reasons))
