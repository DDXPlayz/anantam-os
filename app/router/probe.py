"""Is a voice or listening service really running? (ADR-0019)

An address in the settings says nothing about whether the program behind it is switched on. For services on Anantam's
own machine this asks them (one short request, remembered for a few seconds). For a cloud route it reads what the
router already knows: a key, room in today's free allowance, and no recent run of failures. It never sends audio or
text, and it never opens or closes a route: a call still finds out for itself.
"""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable

import httpx

from app.router.adapters import LOCAL_SPEECH, LOCAL_WHISPER_ENV, is_private_url, whisper_port_clash
from app.router.policy import Priority

REMEMBER = 15.0                  # seconds
TIMEOUT = 1.5
WORDS = {"ready": "running", "ready_cloud": "free cloud service, ready", "not_running": "set up, but not running",
         "not_set_up": "not set up", "resting": "failing or over its free limit, resting"}
_seen: dict[str, tuple[float, bool]] = {}
_lock = threading.Lock()


def answers(url: str, *, get: Callable[..., httpx.Response] | None = None, clock=time.monotonic) -> bool:
    """Does a server answer at this address? Any answer but a server error counts; not every one lists its models."""
    with _lock:
        hit = _seen.get(url)
    if hit is not None and clock() - hit[0] < REMEMBER:
        return hit[1]
    try:
        ok = (get or httpx.get)(f"{url.rstrip('/')}/v1/models", timeout=TIMEOUT).status_code < 500
    except httpx.HTTPError:
        ok = False
    with _lock:
        _seen[url] = (clock(), ok)
    return ok


def state_of(router, route, env=None, get=None) -> str:
    env = env if env is not None else getattr(router, "local_env", None) or os.environ
    name = LOCAL_WHISPER_ENV if route.provider == "whisper_local" else LOCAL_SPEECH.get(route.provider)
    if name is not None:
        url = env.get(name) or ""
        if not route.available or not url or not is_private_url(url) or (
                name == LOCAL_WHISPER_ENV and whisper_port_clash(dict(env))):
            return "not_set_up"
        return "ready" if answers(url, get=get) else "not_running"
    if not route.available:
        return "not_set_up"
    now = router.clock()
    ok = router.health.ok(route.name, now) and router.quotas.has_room(route, now, Priority.INTERACTIVE)
    return "ready" if ok else "resting"


def _routes(router, cap: str, env=None, get=None) -> list[dict]:
    routes = getattr(router, "routes", None) or {}
    out = []
    for r in (routes.values() if isinstance(routes, dict) else routes):
        if cap in r.capabilities:
            state = state_of(router, r, env, get)
            local = r.provider == "whisper_local" or r.provider in LOCAL_SPEECH
            out.append({"route": r.name, "family": r.family, "on": state == "ready", "state": state,
                        "words": WORDS["ready_cloud" if state == "ready" and not local else state],
                        "local": local, "quality": r.quality.get(cap, 0.5)})
    return sorted(out, key=lambda x: (not x["on"], -x["quality"]))


def ears(router, env=None, get=None) -> list[dict]:
    """Every way Arthur can hear a recording, best first, with its real state."""
    return _routes(router, "transcribe", env, get)


def voices(router, env=None, get=None) -> list[dict]:
    """Every way Arthur can speak, except the browser's own voice."""
    return _routes(router, "speak", env, get)
