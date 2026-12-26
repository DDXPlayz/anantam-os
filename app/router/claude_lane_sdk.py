"""The Claude lane through the Claude Agent SDK, signed in with the founder's own Claude plan.

How it signs in: the SDK starts the Claude Code binary it bundles, which uses the login saved by
`claude login` (or `claude /login`) on that machine. No key is passed, read or stored here. If
ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN is set, the binary would bill the paid API instead of the
plan, so every call refuses to run (CLAUDE.md: never set ANTHROPIC_API_KEY; no fallback from free to paid).

Limits: the lane shares the plan's limits with the founder's own Claude Code use. One `Budget` per server caps
Claude calls per day, India time (CLAUDE_LANE_MAX_CALLS, default DEFAULT_MAX_CALLS = 20; 0 switches Claude calls
off). It covers queued lane jobs and direct calls together and starts again at midnight IST. A call with web
research can use several of the plan's messages, so the plan's own limit may still come first: then, when the
plan says "rejected" (usage limit reached), the
lane rests until the reset time the plan reports and raises ProviderError(retry_after=...), so the
router and the lane runner wait instead of hammering. Extra paid usage ("overage") is never used:
if the plan would only continue on overage, the lane stops as if limited.

Two ways in, same rules:
- `lane_runner()` does queued lane jobs (app/workflows/lane.py): strategy, captions, research.
- `claude_lane_adapter()` is a router adapter for the "claude-lane" route. It is only registered when
  CLAUDE_LANE_DIRECT=1, because the route outranks the free models and would otherwise take bulk work.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.config import settings
from app.router.adapters import ProviderError

PAID_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")      # these bill the API: refuse, never just hide
DEFAULT_MAX_CALLS = 20          # Claude calls a day (India time) for the whole server, unless CLAUDE_LANE_MAX_CALLS
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_TIMEOUT = 600.0
LIMIT_WORDS = ("usage limit", "rate limit", "limit reached", "rate_limit", "429")


class ClaudeLaneLimit(ProviderError):
    """The plan's usage limit, or this run's cap. retry_after says how long to rest."""


@dataclass
class Answer:
    text: str
    model: str = ""
    seconds: float = 0.0
    via: str = "sdk"
    usage: dict = field(default_factory=dict)
    limit: dict = field(default_factory=dict)   # last rate-limit status the plan reported (no secrets)


def max_calls_from(env: dict[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    try:
        return max(0, int(env.get("CLAUDE_LANE_MAX_CALLS") or DEFAULT_MAX_CALLS))
    except ValueError:
        return DEFAULT_MAX_CALLS


def _ist_day(epoch: float) -> date:
    return datetime.fromtimestamp(epoch, IST).date()


def _seconds_to_ist_midnight(epoch: float) -> float:
    now = datetime.fromtimestamp(epoch, IST)
    nxt = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), IST)
    return max(60.0, (nxt - now).total_seconds())


@dataclass
class Budget:
    """Claude calls allowed per day (India time), and when the plan's limit resets (epoch seconds)."""
    max_calls: int = DEFAULT_MAX_CALLS
    used: int = 0
    resting_until: float = 0.0
    clock: Callable[[], float] = time.time
    lock: threading.Lock = field(default_factory=threading.Lock)
    day: date | None = None             # the IST day `used` counts

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Budget:
        return cls(max_calls=max_calls_from(env))

    def _roll(self, now: float) -> None:
        today = _ist_day(now)
        if self.day != today:
            self.day, self.used = today, 0

    def take(self) -> None:
        with self.lock:
            now = self.clock()
            if now < self.resting_until:
                raise ClaudeLaneLimit("claude lane: resting until the plan's limit resets",
                                      retry_after=self.resting_until - now)
            self._roll(now)
            if self.used >= self.max_calls:
                raise ClaudeLaneLimit(f"claude lane: today's cap of {self.max_calls} Claude calls is used "
                                      "(CLAUDE_LANE_MAX_CALLS); it starts again at midnight India time",
                                      retry_after=_seconds_to_ist_midnight(now))
            self.used += 1

    @property
    def capped(self) -> bool:
        """Today's calls are used up (and the day hasn't turned yet)."""
        with self.lock:
            self._roll(self.clock())
            return self.used >= self.max_calls

    def rest(self, seconds: float) -> None:
        with self.lock:
            self.resting_until = max(self.resting_until, self.clock() + max(60.0, seconds))

    @property
    def left(self) -> int:
        with self.lock:
            self._roll(self.clock())
            return max(0, self.max_calls - self.used)


_SHARED: dict[str, Budget] = {}
_SHARED_LOCK = threading.Lock()


def shared_budget(env: dict[str, str] | None = None) -> Budget:
    """The server's one daily budget: queued lane jobs and direct Claude calls count against the same cap."""
    with _SHARED_LOCK:
        b = _SHARED.get("claude")
        if b is None:
            b = _SHARED["claude"] = Budget.from_env(env)
        else:
            b.max_calls = max_calls_from(env)
        return b


def paid_credentials_present(env: dict[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    return [k for k in PAID_ENV if env.get(k)]


def _seconds_until(resets_at: Any, now: float) -> float:
    try:
        return max(60.0, float(resets_at) - now)
    except (TypeError, ValueError):
        return 3600.0


# -- the SDK path ---------------------------------------------------------------------------------------------

def _sdk_options(*, web: bool, model: str | None, system: str | None):
    from claude_agent_sdk import ClaudeAgentOptions
    tools = ["WebSearch", "WebFetch"] if web else []
    return ClaudeAgentOptions(
        tools=tools,                 # nothing but (optionally) web search: no files, no shell
        allowed_tools=tools,
        permission_mode="dontAsk",   # anything not allowed above is refused, never prompted for
        max_turns=8 if web else 1,
        model=model or None,
        system_prompt=system,
        setting_sources=[],          # ignore the founder's own CLAUDE.md, hooks and plugins
    )


async def _sdk_ask(prompt: str, *, web: bool, model: str | None, system: str | None) -> Answer:
    """Reads every message to the end, then decides. Raising inside the `async for` leaves the SDK's stream
    half-closed ("aclose(): asynchronous generator is already running") and hides the real error."""
    from claude_agent_sdk import AssistantMessage, RateLimitEvent, ResultMessage, TextBlock, query
    texts: list[str] = []
    ans = Answer("")
    failure = ""
    with _plan_only_environment():
        async for msg in query(prompt=prompt, options=_sdk_options(web=web, model=model, system=system)):
            if isinstance(msg, RateLimitEvent):
                info = msg.rate_limit_info
                ans.limit = {"status": info.status, "resets_at": info.resets_at,
                             "type": getattr(info, "rate_limit_type", None),
                             "utilization": getattr(info, "utilization", None),
                             "overage_status": getattr(info, "overage_status", None)}
            elif isinstance(msg, AssistantMessage):
                ans.model = msg.model or ans.model
                if msg.error == "rate_limit":
                    ans.limit["status"] = "rejected"
                elif msg.error in ("authentication_failed", "billing_error"):
                    failure = f"claude lane: {msg.error} (sign in once with `claude`, then /login, on the plan)"
                texts += [b.text for b in msg.content if isinstance(b, TextBlock)]
            elif isinstance(msg, ResultMessage):
                ans.usage = dict(msg.usage or {})
                if msg.is_error and msg.api_error_status == 429:
                    ans.limit["status"] = "rejected"
                elif msg.is_error:
                    failure = failure or f"claude lane: {msg.subtype} {msg.api_error_status or ''}".strip()
                elif msg.result:
                    texts = [msg.result]
    if failure:
        raise ProviderError(failure)
    ans.text = "\n".join(t for t in texts if t).strip()
    return ans


# Settings that would send Claude Code somewhere other than the founder's plan, or pick a model id meant for
# another tool (e.g. a FreeLLMAPI "auto" left in .env). Hidden from the lane's process while it starts.
REROUTE_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_CODE_USE_")
_ENV_LOCK = threading.Lock()


class _plan_only_environment:
    def __enter__(self):
        _ENV_LOCK.acquire()
        self.saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(REROUTE_ENV_PREFIXES)}
        return self

    def __exit__(self, *exc):
        os.environ.update(self.saved)
        _ENV_LOCK.release()
        return False


def _run_sync(coro):
    """The router is synchronous; run the SDK's coroutine on a private loop (safe inside FastAPI too)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict[str, Any] = {}

    def target():
        try:
            box["v"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 (re-raised below)
            box["e"] = exc
    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join()
    if "e" in box:
        raise box["e"]
    return box["v"]


# -- the CLI path (when the SDK package is not installed) ---------------------------------------------------

def _cli_ask(prompt: str, *, web: bool, model: str | None, system: str | None, timeout: float) -> Answer:
    claude = shutil.which("claude")
    if claude is None:
        raise ProviderError("claude lane: neither claude-agent-sdk nor the claude command is installed")
    env = {k: v for k, v in os.environ.items() if not k.startswith(REROUTE_ENV_PREFIXES)}
    cmd = [claude, "-p", "--output-format", "json"]
    cmd += ["--allowedTools", "WebSearch,WebFetch"] if web else ["--tools", ""]
    if model:
        cmd += ["--model", model]
    if system:
        cmd += ["--system-prompt", system]
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",  # noqa: S603
                       timeout=timeout, env=env)
    out = (r.stdout or "").strip()
    try:
        data = json.loads(out.splitlines()[-1]) if out else {}
    except ValueError:
        data = {"result": out, "is_error": r.returncode != 0}
    text = str(data.get("result") or "").strip()
    low = (text + " " + (r.stderr or "")).lower()
    if data.get("is_error") or r.returncode != 0 or not text:
        if data.get("api_error_status") == 429 or any(w in low for w in LIMIT_WORDS):
            return Answer("", via="cli", limit={"status": "rejected", "resets_at": _reset_from_text(text)})
        raise ProviderError(f"claude lane (cli): exit {r.returncode}: {(r.stderr or text)[-200:]}")
    return Answer(text, via="cli", usage=dict(data.get("usage") or {}),
                  model=",".join((data.get("modelUsage") or {}).keys()))


def _reset_from_text(text: str) -> float | None:
    """`claude -p` says "Claude AI usage limit reached|1764982800" (epoch seconds) when the plan is out."""
    tail = text.rsplit("|", 1)[-1].strip()
    return float(tail) if tail.isdigit() else None


# -- one call, with every guard ---------------------------------------------------------------------------

def ask(prompt: str, *, budget: Budget, web: bool = False, model: str | None = None,
        system: str | None = None, timeout: float = DEFAULT_TIMEOUT,
        sdk: Callable[..., Answer] | None = None, cli: Callable[..., Answer] | None = None,
        clock: Callable[[], float] = time.time) -> Answer:
    found = paid_credentials_present()
    if found:
        raise ProviderError(f"claude lane: refusing to run with {', '.join(found)} set "
                            "(it would bill the API, not the founder's plan)")
    budget.take()
    model = model or os.environ.get("CLAUDE_LANE_MODEL") or None
    t0 = time.monotonic()
    if sdk is None and cli is None:
        try:
            import claude_agent_sdk  # noqa: F401
            sdk = lambda p, **kw: _run_sync(_sdk_ask(p, **kw))   # noqa: E731
        except ImportError:
            cli = lambda p, **kw: _cli_ask(p, timeout=timeout, **kw)   # noqa: E731
    try:
        ans = (sdk or cli)(prompt, web=web, model=model, system=system)
    except ProviderError:
        raise
    except Exception as exc:  # SDK process errors, timeouts
        if getattr(exc, "api_error_status", None) == 429 or any(w in str(exc).lower() for w in LIMIT_WORDS):
            budget.rest(3600.0)
            raise ClaudeLaneLimit("claude lane: the plan's usage limit", retry_after=3600.0) from exc
        raise ProviderError(f"claude lane: {type(exc).__name__}") from exc
    ans.seconds = round(time.monotonic() - t0, 2)
    if ans.limit.get("status") == "rejected":
        # The plan is out. Rest until it resets; never carry on into paid overage.
        wait = _seconds_until(ans.limit.get("resets_at"), clock())
        budget.rest(wait)
        if not ans.text:
            raise ClaudeLaneLimit(f"claude lane: the plan's usage limit is reached; resets in "
                                  f"{int(wait // 60)} min", retry_after=wait)
    if not ans.text:
        raise ProviderError("claude lane: empty answer")
    return ans


# -- lane jobs and the router -------------------------------------------------------------------------------

WEB_KINDS = ("growth.leads", "social.trends", "opportunity", "strategy", "critic")

LANE_PROMPT = """You are doing one job for the assistant system of {org}, a {short}.
Do exactly what the instructions say, using only the context given (and public, official web pages if the job
is research). Never invent facts, numbers or email addresses. Reply with the finished result only, in exactly
the format the instructions ask for: no preamble, no notes to me.

INSTRUCTIONS:
{instructions}

CONTEXT:
{context}
"""


def lane_runner(budget: Budget | None = None, **kw) -> Callable[[Any], str]:
    """runner(job) -> text, for ClaudeLane jobs. Raises ClaudeLaneLimit when the plan or the cap says stop."""
    budget = budget or Budget.from_env()

    def run(job) -> str:
        prompt = LANE_PROMPT.format(org=settings.org_name, short=settings.short, instructions=job.instructions,
                                    context=job.context)
        return ask(prompt, budget=budget, web=job.kind.startswith(WEB_KINDS), **kw).text
    run.budget = budget          # type: ignore[attr-defined]
    return run


def claude_lane_adapter(budget: Budget | None = None, **kw) -> Callable[[Any, Any], str]:
    """Router adapter for the claude-lane route. payload: {"messages": [...]} like the free providers."""
    budget = budget or Budget.from_env()

    def call(route, payload) -> str:
        if "audio" in payload:
            raise ProviderError("claude lane: no transcription")
        msgs = payload.get("messages", [])
        system = "\n\n".join(m["content"] for m in msgs if m.get("role") == "system") or None
        convo = [m for m in msgs if m.get("role") != "system"]
        prompt = convo[-1]["content"] if len(convo) == 1 else "\n\n".join(
            f"{m['role'].upper()}: {m['content']}" for m in convo)
        return ask(prompt, budget=budget, system=system, **kw).text
    call.budget = budget          # type: ignore[attr-defined]
    return call
