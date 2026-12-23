r"""Check Arthur's voice on this computer with the real services: it speaks a sentence, listens to its own recording and
compares. Needs the voice and listening servers (scripts/voice/start-voices.ps1). Nothing leaves this computer.

    .venv\Scripts\python -m tools.voice_check

The microphone and the speaker are not part of this: those need a person (say "Arthur, what's waiting?").
"""
from __future__ import annotations

import re
import sys
import time

from app.core.facts import Sensitivity
from app.router import probe
from app.router.policy import CallResult, Priority

SENTENCES = ("What are we working on?", "Find grants we can apply for.", "Make an Instagram post about our workshop.")


def words(text: str) -> list[str]:
    return re.findall(r"[a-z']+", text.lower())


def check(router, say=print) -> bool:
    """True when every sentence came back right through a voice and an ear on this computer."""
    ready = True
    for kind, routes in (("Listening", probe.ears(router)), ("Voice", probe.voices(router))):
        for r in routes:
            say(f"{kind:10} {r['route']:18} {r['words']}")
        ready &= any(r["on"] and r["local"] for r in routes)
    if not ready:
        say("Not checked: a local voice and local Whisper both have to be running.")
        return False
    ok = True
    for text in SENTENCES:
        start = time.monotonic()
        spoken = router.call("speak", Sensitivity.INTERNAL, {"speak": text}, priority=Priority.INTERACTIVE)
        if not isinstance(spoken, CallResult):
            say(f"FAIL  no voice could say: {text}")
            ok = False
            continue
        heard = router.call("transcribe_scored", Sensitivity.INTERNAL, {
            "audio": spoken.output, "filename": "check.wav", "language": "en"}, priority=Priority.INTERACTIVE)
        got = str(heard.output) if isinstance(heard, CallResult) else ""
        same = words(got) == words(text)
        ok &= same
        say(f"{'PASS' if same else 'FAIL'}  said {text!r}, heard {got!r} ({time.monotonic() - start:.1f} s)")
    return ok


def main() -> int:
    from app.config import settings
    from app.envfile import load_env_file
    from app.router.adapters import build_router
    load_env_file()
    return 0 if check(build_router(settings)) else 1


if __name__ == "__main__":
    sys.exit(main())
