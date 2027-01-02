"""The central model router (Final Architecture, section 6; Blueprint V2.2, section 20.7).

For every call: keep only routes allowed to see the data class, that offer the capability,
that are healthy and have quota; prefer measured quality; fall back; otherwise queue.
Paid routes can exist in the registry but are never selectable. Participant data never
leaves Anantam's own hardware.
"""
from __future__ import annotations

import enum
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any
from collections.abc import Callable

from app.core.facts import Sensitivity
from app.core.floor import stepping_aside

INTERACTIVE_TIMEOUT = 20.0      # seconds one provider gets while a person waits
INTERACTIVE_BUDGET = 40.0       # seconds in all, over every provider tried
LOG_KEEP = 2000
LOCAL_PROVIDERS = {"core_cpu", "worker"}   # Anantam's own server and the optional PC


class Priority(str, enum.Enum):
    INTERACTIVE = "interactive"
    DEADLINE = "deadline"
    BATCH = "batch"
    OVERNIGHT = "overnight"


@dataclass
class Route:
    name: str
    provider: str
    model: str
    family: str
    capabilities: set[str]
    allowed: set[Sensitivity]
    daily_requests: int | None = None      # None = no known limit (local)
    quota_tz: str = "UTC"                  # where the provider's day resets
    paid: bool = False
    available: bool = True                 # e.g. worker offline, lane paused
    quality: dict[str, float] = field(default_factory=dict)
    daily_tokens: int | None = None        # published daily token cap, when the provider has one


@dataclass
class QueueTicket:
    capability: str
    sensitivity: Sensitivity
    priority: Priority
    reason: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class CallResult:
    route: str
    model: str
    output: Any


TZ_OFFSETS = {"UTC": timedelta(0), "America/Los_Angeles": timedelta(hours=-8),
              "Asia/Kolkata": timedelta(hours=5, minutes=30)}


def estimate_tokens(payload: Any, output: Any) -> int:
    """A rough count (4 characters a token) for budgeting. Audio is metered in seconds, not tokens."""
    if not isinstance(payload, dict) or "audio" in payload or "speak" in payload:
        return 0
    if "embed" in payload:                     # what was sent; the answer is numbers, not tokens
        return sum(len(str(t)) for t in payload.get("embed") or ()) // 4
    sent = sum(len(str(m.get("content", ""))) for m in payload.get("messages", []))
    return (sent + len(str(output or ""))) // 4


class QuotaBook:
    """Counts requests and tokens per route per provider-day. A reserve is kept for interactive work."""

    def __init__(self, reserve_fraction: float = 0.1, token_reserve_fraction: float = 0.25) -> None:
        self.used: dict[tuple[str, date], int] = {}
        self.tokens: dict[tuple[str, date], int] = {}
        self.reserve_fraction = reserve_fraction
        self.token_reserve_fraction = token_reserve_fraction   # conversation must survive a busy batch day

    @staticmethod
    def provider_day(route: Route, now: datetime) -> date:
        return (now + TZ_OFFSETS.get(route.quota_tz, timedelta(0))).date()

    def remaining(self, route: Route, now: datetime) -> int | None:
        if route.daily_requests is None:
            return None
        used = self.used.get((route.name, self.provider_day(route, now)), 0)
        return route.daily_requests - used

    def used_today(self, route: Route, now: datetime) -> tuple[int, int]:
        key = (route.name, self.provider_day(route, now))
        return self.used.get(key, 0), self.tokens.get(key, 0)

    def has_room(self, route: Route, now: datetime, priority: Priority) -> bool:
        batch = priority != Priority.INTERACTIVE
        rem = self.remaining(route, now)
        if rem is not None and rem <= (int(route.daily_requests * self.reserve_fraction) if batch else 0):
            return False
        if route.daily_tokens is not None:
            left = route.daily_tokens - self.used_today(route, now)[1]
            if left <= (int(route.daily_tokens * self.token_reserve_fraction) if batch else 0):
                return False
        return True

    def consume(self, route: Route, now: datetime, tokens: int = 0) -> None:
        key = (route.name, self.provider_day(route, now))
        self.used[key] = self.used.get(key, 0) + 1
        self.tokens[key] = self.tokens.get(key, 0) + tokens


    def dump(self) -> list[list]:
        """[route, ISO day, calls, tokens] for the last few days: saved, so a restart can't forget today's use."""
        recent = sorted({d for _, d in self.used}, reverse=True)[:3]
        return [[r, d.isoformat(), n, self.tokens.get((r, d), 0)] for (r, d), n in self.used.items() if d in recent]

    def load(self, days: list[list]) -> None:
        for route, day, calls, tokens in days:
            key = (route, date.fromisoformat(day))
            self.used[key], self.tokens[key] = int(calls), int(tokens)


class Health:
    """A simple circuit breaker: three consecutive errors open the route for a cool-down."""

    def __init__(self, threshold: int = 3, cooldown: timedelta = timedelta(minutes=10)) -> None:
        self.errors: dict[str, int] = {}
        self.open_until: dict[str, datetime] = {}
        self.threshold = threshold
        self.cooldown = cooldown

    def ok(self, route: str, now: datetime) -> bool:
        until = self.open_until.get(route)
        return until is None or now >= until

    def failure(self, route: str, now: datetime) -> None:
        self.errors[route] = self.errors.get(route, 0) + 1
        if self.errors[route] >= self.threshold:
            self.open_until[route] = now + self.cooldown
            self.errors[route] = 0

    def success(self, route: str) -> None:
        self.errors[route] = 0

    def rest(self, route: str, now: datetime, seconds: float) -> None:
        """A provider said 'rate limited, retry after N seconds': rest exactly that long (capped at a day)."""
        self.open_until[route] = now + timedelta(seconds=max(1.0, min(seconds, 86400.0)))
        self.errors[route] = 0


class RouterError(Exception):
    pass


class Router:
    def __init__(self, routes: list[Route], adapters: dict[str, Callable[[Route, Any], Any]] | None = None,
                 quotas: QuotaBook | None = None, health: Health | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.routes = {r.name: r for r in routes}
        self.adapters = adapters or {}
        self.quotas = quotas or QuotaBook()
        self.health = health or Health()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._missed: list[QueueTicket] = []
        self.log: list[dict[str, Any]] = []
        self.embed_models: dict[str, str] = {}     # route -> embedding model (set by build_router; ADR-0030)

    @property
    def queue(self) -> list[QueueTicket]:
        """Calls no route could take in the last 24 hours. Nothing replays them: the caller used its
        fallback (a template, or "I'll try later")."""
        cutoff = self.clock() - timedelta(hours=24)
        self._missed = [t for t in self._missed if t.at > cutoff]
        return self._missed

    # -- policy -------------------------------------------------------
    @staticmethod
    def permitted(route: Route, sensitivity: Sensitivity) -> bool:
        if route.paid:
            return False                                  # never selectable (FD-9)
        if sensitivity is Sensitivity.PARTICIPANT and route.provider not in LOCAL_PROVIDERS:
            return False                                  # hard rule, whatever the config says
        return sensitivity in route.allowed

    def candidates(self, capability: str, sensitivity: Sensitivity, priority: Priority,
                   avoid_families: set[str] | None = None) -> list[Route]:
        now = self.clock()
        avoid = avoid_families or set()
        rs = [r for r in self.routes.values()
              if self.permitted(r, sensitivity)
              and capability in r.capabilities
              and r.available
              and self.health.ok(r.name, now)
              and self.quotas.has_room(r, now, priority)]
        # Prefer a different model family when asked (independent critics and jurors).
        rs.sort(key=lambda r: (r.family in avoid, -r.quality.get(capability, 0.5)))
        return rs

    # -- calling ----------------------------------------------------------
    def call(self, capability: str, sensitivity: Sensitivity, payload: Any, *,
             priority: Priority = Priority.BATCH, avoid_families: set[str] | None = None) -> CallResult | QueueTicket:
        if not isinstance(sensitivity, Sensitivity):
            raise RouterError("every call must declare its data class")   # fail closed
        tried = []
        started = time.monotonic()
        for route in self.candidates(capability, sensitivity, priority, avoid_families):
            adapter = self.adapters.get(route.provider)
            if adapter is None:
                continue
            now = self.clock()
            if priority is Priority.INTERACTIVE and isinstance(payload, dict):
                # A person is waiting: a slow provider gets a short turn, and the whole search for an answer an end.
                left = INTERACTIVE_BUDGET - (time.monotonic() - started)
                if left <= 1:
                    tried.append("out of time")
                    break
                payload = {**payload, "timeout": min(INTERACTIVE_TIMEOUT, left)}
            try:
                with stepping_aside():                       # nobody else waits for this answer (ADR-0023)
                    out = adapter(route, payload)
                if isinstance(out, str) and not out.strip() and "messages" in payload:
                    raise RouterError("empty answer")        # a reply with nothing in it: ask the next one
            except Exception as exc:  # provider error, rate limit, timeout
                retry_after = getattr(exc, "retry_after", None)
                if retry_after is not None:
                    self.health.rest(route.name, now, retry_after)      # rate limited: wait as told
                else:
                    self.health.failure(route.name, now)
                tried.append(f"{route.name}: {type(exc).__name__}")
                continue
            self.quotas.consume(route, now, estimate_tokens(payload, out))
            self.health.success(route.name)
            del self.log[:-LOG_KEEP]
            self.log.append({"route": route.name, "model": route.model, "capability": capability,
                             "sensitivity": sensitivity.value, "at": now.isoformat()})
            return CallResult(route.name, route.model, out)
        reason = "no permitted route available" + (f" ({'; '.join(tried)})" if tried else "")
        ticket = QueueTicket(capability, sensitivity, priority, reason, at=self.clock())
        self.queue.append(ticket)
        return ticket


def default_routes(*, allow_confidential_groq: bool = False,
                   allow_confidential_cloudflare: bool = False,
                   worker_online: bool = False, claude_lane_active: bool = True) -> list[Route]:
    """The launch registry. Limits are published ones (docs/research/2026-12-02-free-tier-limits.md),
    to be replaced by measured values once real keys run."""
    P, INT, C, X = (Sensitivity.PUBLIC, Sensitivity.INTERNAL, Sensitivity.CONFIDENTIAL,
                  Sensitivity.PARTICIPANT)
    groq_classes = {P, INT} | ({C} if allow_confidential_groq else set())
    cf_classes = {P, INT} | ({C} if allow_confidential_cloudflare else set())
    text = {"classify", "extract", "summarise", "draft", "converse"}
    return [
        Route("gemini-flash", "gemini", "gemini-flash (free tier)", "gemini",
              text | {"reason", "research"}, {P}, daily_requests=None,
              quota_tz="America/Los_Angeles", quality={"research": 0.8, "draft": 0.75}),
        Route("groq-large", "groq", "gpt-oss-120b", "gpt-oss", text | {"reason"}, groq_classes,
              daily_requests=1000, daily_tokens=200_000, quality={"reason": 0.75, "extract": 0.8}),
        Route("groq-whisper", "groq", "whisper-large-v3-turbo", "whisper", {"transcribe"}, groq_classes,
              daily_requests=2000, quality={"transcribe": 0.85}),
        Route("cf-small", "cloudflare", "llama-3.1-8b-instruct-fp8-fast", "llama",
              {"classify", "extract", "summarise", "embed", "draft", "converse"}, cf_classes,
              daily_requests=None,          # also the backstop for talking when Groq is resting
              quality={"classify": 0.65, "draft": 0.4, "converse": 0.4, "embed": 0.5}),
        Route("cf-whisper", "cloudflare", "whisper-large-v3-turbo", "whisper", {"transcribe"},
              cf_classes, daily_requests=150, quality={"transcribe": 0.8}),     # inside its free daily allowance
        Route("openrouter-free", "openrouter", "(free model)", "openrouter-mixed",
              {"draft", "reason", "classify"}, {P}, daily_requests=50, quality={"reason": 0.6}),
        Route("core-cpu", "core_cpu", "small local model", "local-small",
              {"classify", "extract", "summarise", "embed", "detect_faces"},
              {P, INT, C, X}, quality={"classify": 0.55, "embed": 0.8}),   # memory by meaning: local first
        Route("pc-worker", "worker", "7-9B local model", "local-mid",
              text | {"image", "embed"}, {P, INT, C, X}, available=worker_online,
              quality={"draft": 0.65, "embed": 0.75}),
        # Looking at photos for the library (app/studio/vision.py). Children are in them, so there is no cloud route.
        Route("pc-vision", "worker", "small local vision model", "local-vision", {"vision"}, {P, INT, C, X},
              available=worker_online, quality={"vision": 0.7}),
        # A.R.T.H.U.R.'s spoken voice, on the founder's PC (heavy local AI lives there). Local only, so any data.
        Route("chatterbox-local", "chatterbox", "chatterbox-turbo (local)", "chatterbox", {"speak"},
              {P, INT, C, X}, available=False, quality={"speak": 0.9}),
        Route("kokoro-local", "kokoro", "kokoro-82m (local)", "kokoro", {"speak"},
              {P, INT, C, X}, available=False, quality={"speak": 0.8}),
        # A.R.T.H.U.R.'s ears on the same PC: faster-whisper (speaches). Local, so any data; preferred for voice.
        Route("whisper-local", "whisper_local", "faster-whisper (local)", "whisper-local",
              {"transcribe", "transcribe_scored"}, {P, INT, C, X}, available=False,
              quality={"transcribe": 0.9, "transcribe_scored": 0.9}),
        Route("claude-lane", "claude_lane", "claude (founder's Claude Code)", "claude",
              {"reason", "reason-independent", "draft", "judge"}, {P, INT},
              available=claude_lane_active, quality={"reason": 0.95, "judge": 0.95, "draft": 0.9}),
        Route("anthropic-api", "anthropic_api", "claude (API)", "claude",
              {"reason", "draft"}, {P, INT, C}, paid=True, available=False),
    ]
