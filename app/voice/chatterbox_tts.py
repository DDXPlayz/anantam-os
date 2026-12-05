"""Expressionistic local TTS adapter for Chatterbox Turbo (MIT) + Two-Stage Interruption Classifier."""

from __future__ import annotations

import re
from typing import Literal
from collections.abc import AsyncIterator

import httpx

from app.voice.pipeline import DEFAULT_BACKCHANNELS


INTERRUPT_CUES = ("wait", "stop", "hold on", "actually", "cancel", "only", "skip", "arthur")


def classify_interruption(
    transcript: str,
    duration_ms: int,
    backchannel_filter: bool = True,
) -> Literal["NOISE", "BACKCHANNEL", "BARGE_IN"]:
    """Two-stage interruption classifier for speech detected while Arthur is speaking."""
    norm = re.sub(r"[^a-z\s-]", "", transcript.lower()).strip()
    if duration_ms < 200 and len(norm) < 3:
        return "NOISE"
    if backchannel_filter and norm in DEFAULT_BACKCHANNELS:
        return "BACKCHANNEL"
    if any(norm.startswith(c) or f" {c}" in norm for c in INTERRUPT_CUES):
        return "BARGE_IN"
    if len(norm.split()) >= 3 or duration_ms >= 380:
        return "BARGE_IN"
    return "BACKCHANNEL"


class ChatterboxLocalSynthesizer:
    """Streams expressive speech from a self-hosted Chatterbox Turbo server (MIT license).

    Supports exaggeration (expressiveness) and cfg_weight (pacing) controls without
    any paid cloud API calls.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8890/v1",
        exaggeration: float = 0.65,
        cfg_weight: float = 0.50,
        timeout_s: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.exaggeration = max(0.1, min(1.0, exaggeration))
        self.cfg_weight = max(0.1, min(1.0, cfg_weight))
        self.timeout_s = timeout_s

    async def stream_pcm(self, text: str, voice: str = "arthur_ref") -> AsyncIterator[bytes]:
        payload = {
            "model": "chatterbox-turbo",
            "voice": voice,
            "input": text,
            "exaggeration": self.exaggeration,
            "cfg_weight": self.cfg_weight,
            "response_format": "pcm",
        }
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:  # noqa: SIM117 (as the kit wrote it)
            async with client.stream("POST", f"{self.base_url}/audio/speech", json=payload) as resp:
                resp.raise_for_status()
                async for chunk in resp.aiter_bytes(chunk_size=4096):
                    if chunk:
                        yield chunk
