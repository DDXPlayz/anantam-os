"""What GET /health answers: the database opens and the scheduler loop is still ticking.

Public and quick (the deploy script, restore script and monitors call it, signed out): a read-only SELECT on the main
database and a look at when the scheduler loop last came round. Says what is wrong in a few words, never a path.
  HEALTH_STALE_SECONDS   how long without a scheduler tick before /health fails (default 300; the loop ticks every
                         60 s, and the first tick gets the same time after start-up)
"""
from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

DEFAULT_STALE_SECONDS = 300.0


class Beat:
    """When the scheduler loop started and last came round (monotonic seconds); kept on the app state."""

    def __init__(self) -> None:
        self.running = False
        self.started: float | None = None
        self.last: float | None = None

    def start(self, now: float | None = None) -> None:
        self.running, self.started = True, time.monotonic() if now is None else now

    def tick(self, now: float | None = None) -> None:
        self.last = time.monotonic() if now is None else now


def database_problem(path: str | None) -> str | None:
    if not path or path == ":memory:":
        return None
    try:
        con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return f"database: {type(exc).__name__}"
    return None


def scheduler_problem(beat: Beat | None, now: float, stale: float) -> tuple[str | None, int | None]:
    """(problem, seconds since the last tick). No loop running (tests, AOS_SCHEDULER=0) is not a problem."""
    if beat is None or not beat.running:
        return None, None
    if beat.last is None:
        waited = now - beat.started if beat.started is not None else 0.0
        return ("scheduler: no tick since start-up" if waited > stale else None), None
    ago = now - beat.last
    return (f"scheduler: last tick {int(ago)} s ago" if ago > stale else None), int(ago)


def check(beat: Beat | None, environ: Mapping[str, str] | None = None, now: float | None = None) -> tuple[int, dict]:
    env: Mapping[str, str] = os.environ if environ is None else environ
    now = time.monotonic() if now is None else now
    try:
        stale = float(env.get("HEALTH_STALE_SECONDS") or DEFAULT_STALE_SECONDS)
    except ValueError:
        stale = DEFAULT_STALE_SECONDS
    problems = []
    db = database_problem(env.get("AOS_DB_PATH"))
    if db:
        problems.append(db)
    sched, ago = scheduler_problem(beat, now, stale)
    if sched:
        problems.append(sched)
    body: dict[str, Any] = {"ok": not problems}
    if ago is not None:
        body["last_tick_s"] = ago
    if problems:
        body["problems"] = problems
        return 503, body
    return 200, body
