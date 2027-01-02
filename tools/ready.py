r"""Is everything up? The check behind "Check what works" in Arthur's settings window, for the day of a demo.

    python -m tools.ready               one tiny real call per free AI service, one to Claude (uses your plan)
    python -m tools.ready --no-claude   without the Claude call

Says in plain words what answered and what to do about the rest. No key is ever printed, nothing is posted or sent to a
person. Exit code 0 when Arthur can hold a conversation and understand speech.
"""
from __future__ import annotations

import io
import os
import sys
import wave
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from app.core.facts import Sensitivity
from app.router.policy import CallResult, Priority

NAMES = {"groq": "Groq", "gemini": "Gemini", "cloudflare": "Cloudflare", "openrouter": "OpenRouter",
         "cerebras": "Cerebras", "mistral": "Mistral", "freellmapi": "the free pool", "core_cpu": "the local model",
         "worker": "the local model"}
CLAUDE_FIX = "Install Claude Code, run `claude` in Terminal, type /login and sign in with your Claude plan."


def one_second_of_quiet() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000)
    return out.getvalue()


def talking(rows: list[dict]) -> tuple[bool, str]:
    def names(good: bool) -> list[str]:
        return list(dict.fromkeys(NAMES.get(r["provider"], r["provider"]) for r in rows
                                  if r["provider"] != "claude_lane" and r["seconds"] is not None and r["ok"] == good))
    up = names(True)
    down = [n for n in names(False) if n not in up]
    if up:
        return True, f"{', '.join(up)} answered." + (f" No answer from {', '.join(down)}." if down else "")
    if down:
        return False, f"no answer from {', '.join(down)}. Check the key, or the free limit may be used up for now."
    return False, "no AI key yet. Add a free Groq key."


def hearing(router) -> tuple[bool, str]:
    """A second of silence: what comes back doesn't matter, only that a service took it."""
    got = router.call("transcribe", Sensitivity.INTERNAL, {"audio": one_second_of_quiet(), "filename": "quiet.wav"},
                      priority=Priority.INTERACTIVE)
    if isinstance(got, CallResult):
        return True, "a speech service answered."
    return False, "no speech service answered, so Arthur hears his name but not the request. A Groq key covers it."


def writing(row: dict) -> tuple[bool, str]:
    if row["ok"]:
        return True, "your Claude plan answered."
    note = str(row["note"])
    if "refused" in note:
        return False, "a paid Anthropic key is set, so Arthur won't use Claude. Remove it: the plan needs no key."
    if "limit" in note.lower():
        return False, "signed in, but your plan's usage limit is reached for now."
    return False, f"Claude didn't answer. {CLAUDE_FIX}"


def drawing(pipeline) -> tuple[bool, str]:
    if not pipeline.installed:
        return False, "the design pack isn't added yet, so posts get a plain cover."
    if not pipeline.browser():
        return False, f"design pack {pipeline.version()} is here, but it needs Google Chrome to draw. Install Chrome."
    return True, f"design pack {pipeline.version()} is ready."


def check(env: dict[str, str], *, claude: bool = True, router=None, rows: Callable | None = None,
          claude_row: Callable | None = None, pipeline=None) -> list[tuple[str, bool, str]]:
    from app.config import Settings, settings
    from app.router import check as routes
    from app.router.adapters import build_router
    from app.studio.pipeline import Pipeline
    from tools.social_pipeline import home
    router = router or build_router(Settings(), env=env, claude_lane_active=False)
    pipeline = pipeline or Pipeline(home(env), name=settings.org_name, about=settings.about)
    jobs: list[tuple[str, Callable[[], tuple[bool, str]]]] = [
        ("Conversation", lambda: talking((rows or routes.check)(env))),
        ("Understanding speech", lambda: hearing(router))]
    if claude:
        jobs.append(("Writing with Claude", lambda: writing((claude_row or routes.check_claude)())))
    jobs.append(("Drawing posts", lambda: drawing(pipeline)))

    def run(job) -> tuple[str, bool, str]:
        try:
            return (job[0], *job[1]())
        except Exception as exc:  # noqa: BLE001 - one broken part must not hide the others
            return job[0], False, f"the check itself failed ({type(exc).__name__})."
    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(run, jobs))


def main(argv: list[str] | None = None) -> int:
    from app.envfile import load_env_file
    load_env_file()
    got = check(dict(os.environ), claude="--no-claude" not in (sys.argv[1:] if argv is None else argv))
    for name, ok, says in got:
        print(f"{'OK' if ok else 'NOT YET'}  {name}: {says}")
    return 0 if all(ok for name, ok, _ in got if name in ("Conversation", "Understanding speech")) else 1


if __name__ == "__main__":
    sys.exit(main())
