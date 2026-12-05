"""Self-hosted TTS implementations for A.R.T.H.U.R. (Kokoro-82M primary, Piper fallback).

100% local / zero paid AI:
- Primary: Kokoro-82M via local `kokoro-fastapi` container on 127.0.0.1:8880 (Apache 2.0)
- Fallback: Local `piper` CLI subprocess returning raw 16-bit PCM chunks.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx


class KokoroFastAPISynthesizer:
    """Streams PCM/WAV audio from a local Kokoro-82M FastAPI server."""

    def __init__(self, base_url: str = "http://127.0.0.1:8880/v1", timeout_s: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    async def stream_pcm(self, text: str, voice: str = "bm_george") -> AsyncIterator[bytes]:
        payload = {
            "model": "kokoro",
            "voice": voice,
            "input": text,
            "response_format": "pcm",
        }
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:  # noqa: SIM117 (as the kit wrote it)
            async with client.stream("POST", f"{self.base_url}/audio/speech", json=payload) as resp:
                resp.raise_for_status()
                async for chunk in resp.aiter_bytes(chunk_size=4096):
                    if chunk:
                        yield chunk


class PiperSubprocessSynthesizer:
    """Zero-dependency local Piper TTS fallback streaming raw PCM over stdout."""

    def __init__(self, piper_bin: str = "piper", model_path: str = "models/en_GB-alan-medium.onnx") -> None:
        self.piper_bin = piper_bin
        self.model_path = model_path

    async def stream_pcm(self, text: str, voice: str = "") -> AsyncIterator[bytes]:
        proc = await asyncio.create_subprocess_exec(
            self.piper_bin,
            "--model",
            voice or self.model_path,
            "--output-raw",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(text.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
        try:
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                yield chunk
        finally:
            if proc.returncode is None:
                proc.terminate()
                await proc.wait()
