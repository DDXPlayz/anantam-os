"""Append-only event log with subscribers, plus the audit log."""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from collections.abc import Callable

MAX_CASCADE_DEPTH = 3  # automated hops from a human or external trigger


@dataclass(frozen=True)
class Event:
    type: str
    source: str
    subjects: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)
    sensitivity: str = "internal"
    depth: int = 0
    correlation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    causation_id: str | None = None
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: uuid.uuid4().hex)


class EventLog:
    def __init__(self) -> None:
        self._events: list[Event] = []
        self._subs: dict[str, list[Callable[[Event], None]]] = defaultdict(list)
        self.dropped_for_depth: list[Event] = []
        self.listeners: list[Callable[[Event], None]] = []     # every event (e.g. the journal)
        # What to do when one department's handler fails. Set: it is recorded and the others still hear the event.
        self.on_error: Callable[[Event, Exception], None] | None = None

    def load(self, events: list[Event]) -> None:
        """Restore history at start-up. Handlers are not re-run."""
        self._events.extend(events)

    def subscribe(self, event_type: str, handler: Callable[[Event], None]) -> None:
        self._subs[event_type].append(handler)

    def publish(self, event: Event) -> Event:
        for listener in self.listeners:
            listener(event)
        self._events.append(event)
        if event.depth >= MAX_CASCADE_DEPTH:
            # Recorded, but not fanned out: stops runaway agent cascades.
            self.dropped_for_depth.append(event)
            return event
        for handler in list(self._subs.get(event.type, [])):
            try:
                handler(event)
            except Exception as exc:
                if self.on_error is None:
                    raise
                self.on_error(event, exc)
        return event

    def child(self, parent: Event, type: str, source: str, **kw: Any) -> Event:
        """Create an event caused by another, one hop deeper."""
        return Event(type=type, source=source, depth=parent.depth + 1,
                     correlation_id=parent.correlation_id, causation_id=parent.id, **kw)

    def all(self) -> list[Event]:
        return list(self._events)

    def erase(self, gone: Callable[[Event], bool]) -> int:
        """Erasure only (ADR-0027): drop matching events from memory."""
        before = len(self._events)
        self._events = [e for e in self._events if not gone(e)]
        self.dropped_for_depth = [e for e in self.dropped_for_depth if not gone(e)]
        return before - len(self._events)


@dataclass(frozen=True)
class AuditEntry:
    actor: str
    action: str
    target: str
    result: str
    reason: str = ""
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class AuditLog:
    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []
        self.listeners: list[Callable[[AuditEntry], None]] = []

    def load(self, entries: list[AuditEntry]) -> None:
        self._entries.extend(entries)

    def record(self, actor: str, action: str, target: str, result: str, reason: str = "") -> AuditEntry:
        entry = AuditEntry(actor, action, target, result, reason)
        for listener in self.listeners:
            listener(entry)
        self._entries.append(entry)
        return entry

    def entries(self) -> list[AuditEntry]:
        return list(self._entries)

    def erase(self, gone: Callable[[AuditEntry], bool]) -> int:
        """Erasure only (ADR-0027): drop matching entries from memory. The erasure's own entry is written after."""
        before = len(self._entries)
        self._entries = [a for a in self._entries if not gone(a)]
        return before - len(self._entries)
