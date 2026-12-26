"""The work board: every piece of work a department was asked to do, from the request to a real result (ADR-0019).

Before this, a request like "find us sponsors" was filed on a list that nothing ran. Now it becomes a work item that a
department's capability starts, and whose state is read from the thing that is really happening: the AI job, the
approval card or the hand-off job behind it. Nothing here guesses: an item is done only when that thing says so.

  waiting         another item has to finish first (or failed: the item says which)
  queued          can start now
  with_ai         an AI job is queued or running
  needs_approval  a card is on the approval desk
  scheduled       approved, goes out at its time
  needs_person    a person has a job to do by hand
  done / failed / cancelled

The board runs in the organisation's turn order like everything else, keeps no secrets, and never sends anything: a
capability goes through the gate, the approval desk and the router exactly as before.
"""

from __future__ import annotations

import enum
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.events import AuditLog, Event, EventLog

MAX_ATTEMPTS = 2  # an unusable answer is asked for once more, then the item fails and says why
KEEP_FINISHED = timedelta(days=60)
MAX_LOG = 20


class WorkStatus(str, enum.Enum):
    WAITING = "waiting"
    QUEUED = "queued"
    WITH_AI = "with_ai"
    NEEDS_APPROVAL = "needs_approval"
    SCHEDULED = "scheduled"
    NEEDS_PERSON = "needs_person"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


FINISHED = {WorkStatus.DONE, WorkStatus.FAILED, WorkStatus.CANCELLED}


@dataclass
class WorkItem:
    action: str  # the capability's key, e.g. "social.post"
    department: str
    title: str
    params: dict[str, Any] = field(default_factory=dict)
    by: str = ""  # who asked
    goal: str = ""  # the goal it belongs to ("G3"), if any
    step: str = ""  # its name inside the goal's plan
    after: list[str] = field(default_factory=list)  # item ids that must finish first
    status: WorkStatus = WorkStatus.QUEUED
    note: str = ""  # what it is doing or waiting for, in plain words
    refs: dict[str, str] = field(default_factory=dict)  # what is behind it: lane, request, campaign, ...
    result: dict[str, Any] = field(default_factory=dict)  # {"summary": one line, "text": ..., plus structured data}
    error: str = ""
    attempts: int = 0
    skipped: bool = False  # cancelled by a person so that what follows can go on without it
    log: list[list[str]] = field(default_factory=list)  # [ISO time, status, note]
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = ""

    @property
    def open(self) -> bool:
        return self.status not in FINISHED


@dataclass
class Step:
    """What a capability reports back: where the item is now."""

    status: WorkStatus
    note: str = ""
    refs: dict[str, str] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    again: bool = False  # the answer was unusable: worth one more try


def done(summary: str, text: str = "", **data: Any) -> Step:
    return Step(WorkStatus.DONE, summary, result={"summary": summary, "text": text, **data})


def failed(error: str, *, again: bool = False) -> Step:
    return Step(WorkStatus.FAILED, error, error=error, again=again)


@dataclass
class Capability:
    """One thing a department can really do."""

    key: str
    department: str
    label: str  # "write one post": used in help and by the routing model
    needs: tuple[str, ...]  # any one of these permissions is enough to ask for it
    start: Callable[[WorkItem, dict[str, dict]], Step]  # (item, results of the items it came after, by step name)
    follow: Callable[[WorkItem], Step | None] | None = None  # None = nothing changed
    params: dict[str, str] = field(default_factory=dict)  # name -> what it means, for the routing model


@dataclass
class Goal:
    """Something bigger, done by several departments: a plan of work items with a summary at the end."""

    title: str
    by: str
    source: str = "chat"  # chat, or "approval:<id>" for an approved strategist campaign
    status: str = "active"  # active, done, stopped
    data: dict[str, Any] = field(default_factory=dict)  # e.g. the numbers when it started
    summary: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: datetime | None = None
    id: str = ""


class WorkBoard:
    def __init__(self, events: EventLog, audit: AuditLog, clock: Callable[[], datetime] | None = None) -> None:
        self.events, self.audit = events, audit
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.items: dict[str, WorkItem] = {}
        self.goals: dict[str, Goal] = {}
        self.capabilities: dict[str, Capability] = {}
        self.on_change: Callable[[WorkItem], None] = lambda item: None
        self.on_goal_done: Callable[[Goal], None] = lambda goal: None
        self._advancing: set[int] = set()  # threads inside advance()
        self._busy: set[str] = set()  # items a department is working on right now, perhaps waiting for an AI
        self._next = {"W": 1, "G": 1}

    # -- set-up and storage -----------------------------------------------------------------------
    def register(self, cap: Capability) -> None:
        self.capabilities[cap.key] = cap

    def _id(self, letter: str) -> str:
        n = self._next[letter]
        self._next[letter] = n + 1
        return f"{letter}{n}"

    def load(self, items: list[dict], goals: list[dict]) -> None:
        for d in items:
            w = WorkItem(**{**d, "status": WorkStatus(d["status"]), "log": [list(x) for x in d.get("log", [])]})
            self.items[w.id] = w
        for d in goals:
            g = Goal(**d)
            self.goals[g.id] = g
        for letter, ids in (("W", self.items), ("G", self.goals)):
            self._next[letter] = max([int(i[1:]) for i in ids if i[1:].isdigit()], default=0) + 1

    # -- adding work ------------------------------------------------------------------------------
    def add(
        self,
        action: str,
        title: str,
        params: dict | None = None,
        *,
        by: str = "",
        goal: str = "",
        step: str = "",
        after: list[str] | None = None,
    ) -> WorkItem:
        cap = self.capabilities[action]
        now = self.clock()
        w = WorkItem(
            action,
            cap.department,
            " ".join(title.split())[:160],
            dict(params or {}),
            by=by,
            goal=goal,
            step=step,
            after=list(after or []),
            created_at=now,
            updated_at=now,
            id=self._id("W"),
        )
        if w.after:
            w.status = WorkStatus.WAITING
        self.items[w.id] = w
        self.audit.record(by or "system", "work.added", w.id, w.status.value, f"{w.action}: {w.title}"[:200])
        self._changed(w)
        return w

    def add_goal(self, title: str, by: str, *, source: str = "chat", data: dict | None = None) -> Goal:
        g = Goal(
            " ".join(title.split())[:200], by, source, data=dict(data or {}), created_at=self.clock(), id=self._id("G")
        )
        self.goals[g.id] = g
        self.audit.record(by or "system", "goal.added", g.id, "active", g.title)
        return g

    def of_goal(self, gid: str) -> list[WorkItem]:
        return [w for w in self.items.values() if w.goal == gid]

    # -- moving work along ------------------------------------------------------------------------
    def advance(self) -> int:
        """Start what can start and read where the rest really is. Safe to call often, from inside itself, and while
        another call waits for an AI: that one's item is left alone."""
        me = threading.get_ident()
        if me in self._advancing:
            return 0
        self._advancing.add(me)
        moved = 0
        try:
            for _ in range(len(self.items) + 1):  # one finished item can free the next
                n = sum(self._advance_one(w) for w in list(self.items.values()) if w.open)
                moved += n
                if not n:
                    break
            for g in list(self.goals.values()):
                items = self.of_goal(g.id)
                if g.status == "active" and items and not any(w.open for w in items):
                    g.status, g.finished_at = "done", self.clock()
                    self.events.publish(Event(type="goal.done", source="work", payload={"goal": g.id}))
                    self.on_goal_done(g)
                    moved += 1
        finally:
            self._advancing.discard(me)
        return moved

    def _advance_one(self, w: WorkItem) -> bool:
        if w.id in self._busy or not w.open:
            return False
        self._busy.add(w.id)
        try:
            return self._step(w)
        finally:
            self._busy.discard(w.id)

    def _step(self, w: WorkItem) -> bool:
        cap = self.capabilities.get(w.action)
        if cap is None:
            return self._apply(w, failed(f"nothing here can do '{w.action}' any more"))
        if w.status is WorkStatus.WAITING:
            before = [self.items[i] for i in w.after if i in self.items]
            stuck = [b for b in before if b.status in FINISHED and b.status is not WorkStatus.DONE and not b.skipped]
            if stuck:
                return self._note(
                    w,
                    f"{stuck[0].id} ({stuck[0].title[:60]}) {stuck[0].status.value}. "
                    f"Say 'retry {stuck[0].id}' or 'skip {stuck[0].id}'.",
                )
            left = [b for b in before if b.open]
            if left:
                return self._note(w, "after " + ", ".join(b.id for b in left))
            w.status, w.note = WorkStatus.QUEUED, ""
        if w.status is WorkStatus.QUEUED:
            w.attempts += 1
            inputs = {self.items[i].step or i: self.items[i].result for i in w.after if i in self.items}
            try:
                step = cap.start(w, inputs)
            except Exception as exc:  # one department's failure must never stop the others
                step = failed(f"{type(exc).__name__}: {exc}"[:300])
            return self._apply(w, step)
        if cap.follow is None:
            return False
        try:
            step = cap.follow(w)
        except Exception as exc:
            step = failed(f"{type(exc).__name__}: {exc}"[:300])
        return step is not None and self._apply(w, step)

    def _note(self, w: WorkItem, note: str) -> bool:
        if w.note != note:
            w.note, w.updated_at = note, self.clock()
        return False

    def _apply(self, w: WorkItem, step: Step) -> bool:
        w.refs.update(step.refs)
        if w.status is WorkStatus.CANCELLED:  # a person cancelled it while the department was busy with it
            return False
        if step.status is WorkStatus.FAILED and step.again and w.attempts < MAX_ATTEMPTS:
            w.log.append([self.clock().isoformat(), "retry", step.error[:200]])
            w.status, w.note, w.refs = WorkStatus.QUEUED, f"trying again: {step.error}"[:300], {}
            w.updated_at = self.clock()
            return True
        if step.status is w.status and step.note == w.note and not step.result:
            return False
        same = step.status is w.status
        w.status, w.note, w.updated_at = step.status, step.note[:400], self.clock()
        w.error = step.error[:400] if step.status is WorkStatus.FAILED else ""
        if step.result:
            w.result = {**w.result, **step.result}
        if not same:
            self._changed(w)
        return not same

    def _changed(self, w: WorkItem) -> None:
        w.log = (w.log + [[self.clock().isoformat(), w.status.value, (w.error or w.note)[:200]]])[-MAX_LOG:]
        self.events.publish(
            Event(
                type=f"work.{w.status.value}",
                source="work",
                payload={"item": w.id, "action": w.action, "department": w.department},
            )
        )
        self.on_change(w)

    # -- what a person can do ---------------------------------------------------------------------
    def retry(self, wid: str, by: str) -> bool:
        w = self.items.get(wid)
        if w is None or w.status not in (WorkStatus.FAILED, WorkStatus.CANCELLED):
            return False
        w.status, w.note, w.error, w.refs, w.attempts, w.skipped = (
            (WorkStatus.WAITING if w.after else WorkStatus.QUEUED),
            "",
            "",
            {},
            0,
            False,
        )
        w.updated_at = self.clock()
        g = self.goals.get(w.goal)
        if g is not None and g.status == "done":
            g.status, g.finished_at = "active", None
        self.audit.record(by, "work.retried", wid, w.status.value)
        self._changed(w)
        return True

    def cancel(self, wid: str, by: str, *, skip: bool = False) -> bool:
        w = self.items.get(wid)
        if w is None or (not w.open and not (skip and w.status is not WorkStatus.DONE)):
            return False
        w.status, w.skipped, w.error = WorkStatus.CANCELLED, skip, ""
        w.note, w.updated_at = f"{'skipped' if skip else 'cancelled'} by {by}", self.clock()
        self.audit.record(by, "work.skipped" if skip else "work.cancelled", wid, w.status.value)
        self._changed(w)
        return True

    def stop_goal(self, gid: str, by: str) -> int:
        g = self.goals.get(gid)
        if g is None or g.status != "active":
            return 0
        n = sum(self.cancel(w.id, by) for w in self.of_goal(gid) if w.open)
        g.status, g.finished_at = "stopped", self.clock()
        self.audit.record(by, "goal.stopped", gid, "stopped")
        return n

    # -- reading ----------------------------------------------------------------------------------
    def open_items(self, department: str | None = None) -> list[WorkItem]:
        return [w for w in self.items.values() if w.open and (department is None or w.department == department)]

    def last_finished(self, department: str) -> WorkItem | None:
        return max(
            (w for w in self.items.values() if w.department == department and not w.open),
            key=lambda w: w.updated_at,
            default=None,
        )

    def same_open(self, action: str, params: dict) -> WorkItem | None:
        """The same request, still under way: asking twice must not do it twice."""
        return next(
            (w for w in self.items.values() if w.open and w.action == action and not w.goal and w.params == params),
            None,
        )

    def tidy(self) -> list[str]:
        """Finished work leaves the board after two months. Facts, drafts and the audit log stay. Returns the ids."""
        cut = self.clock() - KEEP_FINISHED
        keep = {i for w in self.items.values() if w.open for i in w.after}
        gone = [
            w.id
            for w in self.items.values()
            if not w.open
            and w.updated_at < cut
            and w.id not in keep
            and (not w.goal or self.goals.get(w.goal) is None or self.goals[w.goal].status != "active")
        ]
        for wid in gone:
            del self.items[wid]
        return gone
