"""Checks every AI route with one tiny real call and prints a table. Key values are never printed or logged.

    .venv\\Scripts\\python -m app.router.check            free providers and local models from .env
    .venv\\Scripts\\python -m app.router.check --claude   also one call to the Claude lane (uses your plan)

Each route gets "Reply with the single word OK". The table shows whether it answered, how long it took,
which model id was asked for, and what the provider says about its limits (from response headers).
A copy goes to data/provider-check-<time>.md.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone

PROMPT = {"messages": [{"role": "user", "content": "Reply with the single word OK."}], "max_tokens": 256}
# routes that only do these are not chat
SKIP_CAPS = {"transcribe", "transcribe_scored", "embed", "detect_faces", "image", "speak"}


def why(route, env: dict[str, str]) -> str:
    """Why a route is off, without ever showing a value."""
    from app.router.adapters import LOCAL_URLS, PROVIDERS, is_private_url
    if route.paid:
        return "paid route: never called"
    from app.router.adapters import LOCAL_SPEECH, LOCAL_WHISPER_ENV
    local = dict(LOCAL_URLS, **LOCAL_SPEECH, whisper_local=LOCAL_WHISPER_ENV)
    if route.provider in local:
        url = env.get(local[route.provider], "")
        return f"{local[route.provider]} not set" if not url else (
            "address is not private" if not is_private_url(url) else "off")
    p = PROVIDERS.get(route.provider)
    if p is None:
        return "off"
    missing = [k for k in (p.key_env, "CLOUDFLARE_ACCOUNT_ID" if "{account}" in p.base_url else "",
                           "FREELLMAPI_URL" if "{freellmapi}" in p.base_url else "") if k and not env.get(k)]
    return f"{', '.join(missing)} not set" if missing else "off"


def check(env: dict[str, str], *, claude: bool = False, adapters=None, claude_ask=None) -> list[dict]:
    from app.config import Settings
    from app.router.adapters import OBSERVED_LIMITS, build_router, model_id
    router = build_router(Settings(), env=env, worker_online=bool(env.get("WORKER_URL")),
                          claude_lane_active=False)
    adapters = adapters or router.adapters
    rows = []
    for route in router.routes.values():
        if route.provider == "claude_lane" or not (route.capabilities - SKIP_CAPS):
            continue
        row = {"route": route.name, "provider": route.provider, "model": model_id(route, env),
               "ok": False, "seconds": None, "answer": "", "note": "", "limits": ""}
        if not route.available or route.paid:
            row["note"] = why(route, env)
            rows.append(row)
            continue
        t0 = time.monotonic()
        try:
            out = adapters[route.provider](route, dict(PROMPT))
            row["ok"] = bool(out.strip())
            row["answer"] = " ".join(out.split())[:40]
            row["note"] = "answered" if row["ok"] else "empty answer"
        except Exception as exc:  # report, never raise: one bad provider must not hide the others
            wait = getattr(exc, "retry_after", None)
            row["note"] = f"{type(exc).__name__}: {exc}"[:120] + (f" (rest {int(wait)}s)" if wait else "")
        row["seconds"] = round(time.monotonic() - t0, 2)
        seen = OBSERVED_LIMITS.get(route.provider, {})
        if seen.get("requests_left") is not None or seen.get("tokens_left") is not None:
            row["limits"] = f"{seen.get('requests_left', '?')} req / {seen.get('tokens_left', '?')} tok left"
        rows.append(row)
    if claude:
        rows.append(check_claude(claude_ask))
    return rows


def check_claude(claude_ask=None) -> dict:
    from app.router.claude_lane_sdk import Budget, ask, paid_credentials_present
    row = {"route": "claude-lane", "provider": "claude_lane",
           "model": os.environ.get("CLAUDE_LANE_MODEL", "plan default"),
           "ok": False, "seconds": None, "answer": "", "note": "", "limits": ""}
    try:
        import claude_agent_sdk  # noqa: F401
        via = "Agent SDK"
    except ImportError:
        via = "claude -p (SDK not installed)"
    if paid_credentials_present():
        row["note"] = "ANTHROPIC_API_KEY/AUTH_TOKEN set: refused (would bill the API)"
        return row
    t0 = time.monotonic()
    try:
        ans = (claude_ask or ask)(PROMPT["messages"][0]["content"], budget=Budget(max_calls=1))
        row.update(ok=True, answer=" ".join(ans.text.split())[:40], model=ans.model or row["model"],
                   note=f"answered via {via}")
        lim = ans.limit
        if lim:
            util = lim.get("utilization")
            row["limits"] = f"{lim.get('status')}" + (f", {round(util * 100)}% of {lim.get('type')}"
                                                      if isinstance(util, (int, float)) else "")
    except Exception as exc:
        wait = getattr(exc, "retry_after", None)
        row["note"] = f"{type(exc).__name__}: {exc}"[:120] + (f" (rest {int(wait)}s)" if wait else "")
    row["seconds"] = round(time.monotonic() - t0, 2)
    return row


def table(rows: list[dict]) -> str:
    lines = ["| Route | Works | Seconds | Model asked for | Answer | Limits seen | Note |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        works = "yes" if r["ok"] else ("off" if r["seconds"] is None else "no")
        lines.append(f"| {r['route']} | {works} | {r['seconds'] if r['seconds'] is not None else ''} | "
                     f"{r['model']} | {r['answer']} | {r['limits']} | {r['note'].replace('|', '/')} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--claude", action="store_true", help="also make one Claude lane call (uses your plan)")
    p.add_argument("--out", default="data")
    args = p.parse_args(argv)
    from app.envfile import load_env_file
    load_env_file()
    rows = check(dict(os.environ), claude=args.claude)
    text = table(rows)
    print(text)
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, f"provider-check-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"# Provider check {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n\n{text}\n")
    print(f"\nSaved: {path}")
    return 0 if any(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
