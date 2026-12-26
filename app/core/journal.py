"""Durable storage on SQLite (Python's built-in database): nothing is lost when the server restarts.

- facts, audit and events are append-only tables: the database itself refuses UPDATE and DELETE.
- records holds things whose state changes (approvals, activities), keyed by kind and id.
- One controlled exception (ADR-0027): a recorded erasure (a guardian withdrawing a child's data) may overwrite the
  rows it names with a tombstone, {"erased": "<erasure id>"}. The database refuses any other change, and erasures
  and erased_rows are append-only themselves: who asked, when and why stays, the erased content doesn't.
The PostgreSQL schema in db/migrations follows the same shape; switching later is a data copy.
"""
from __future__ import annotations

import contextlib
import dataclasses
import enum
import json
import sqlite3
import threading
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from app.core.events import AuditEntry, Event
from app.core.facts import ClaimLevel, Fact, Sensitivity, Status

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts  (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit  (seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, type TEXT, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS records (kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL,
                                    PRIMARY KEY (kind, id));
CREATE TABLE IF NOT EXISTS erasures (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
                                     body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS erased_rows (erasure TEXT NOT NULL, tbl TEXT NOT NULL, row INTEGER NOT NULL,
                                        PRIMARY KEY (tbl, row));
"""
APPEND_ONLY = ["facts", "audit", "events"]
ERASURE_LEDGERS = ["erasures", "erased_rows"]
KEEP_COLUMNS = {"facts": ("id",), "audit": (), "events": ("id", "type")}
TOMBSTONE = '{"erased": "'


def tombstone(erasure_id: str) -> str:
    return TOMBSTONE + erasure_id + '"}'


def _update_guard(t: str) -> str:
    """An UPDATE is allowed only to the tombstone of the erasure recorded for that very row."""
    keep = "".join(f" AND NEW.{c} IS OLD.{c}" for c in KEEP_COLUMNS[t])
    return (f"CREATE TRIGGER {t}_no_update BEFORE UPDATE ON {t} WHEN NOT (NEW.seq IS OLD.seq{keep} AND NEW.body IS "  # noqa: S608 (fixed table names)
            f"('{TOMBSTONE}' || (SELECT erasure FROM erased_rows WHERE tbl = '{t}' AND row = OLD.seq) || '\"}}')) "
            f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")


def _default(o: Any) -> Any:
    if isinstance(o, datetime | date):
        return {"__dt__": o.isoformat(), "date_only": not isinstance(o, datetime)}
    if isinstance(o, enum.Enum):
        return o.value
    if isinstance(o, set | frozenset):
        return sorted(o)
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    raise TypeError(f"cannot store {type(o).__name__}")


def dumps(obj: Any) -> str:
    return json.dumps(dataclasses.asdict(obj) if dataclasses.is_dataclass(obj) else obj,
                      default=_default, ensure_ascii=False)


def _dt(v: Any) -> Any:
    if isinstance(v, dict) and "__dt__" in v:
        return date.fromisoformat(v["__dt__"]) if v.get("date_only") else datetime.fromisoformat(v["__dt__"])
    return v


def fact_from(d: dict) -> Fact:
    return Fact(subject=d["subject"], kind=d["kind"], value=d["value"], source=d["source"], writer=d["writer"],
                status=Status(d["status"]), sensitivity=Sensitivity(d["sensitivity"]),
                claim_level=ClaimLevel(d["claim_level"]) if d.get("claim_level") is not None else None,
                approximate=d.get("approximate", False), route=d.get("route"),
                model_version=d.get("model_version"), supersedes=d.get("supersedes"),
                valid_from=_dt(d["valid_from"]), recorded_at=_dt(d["recorded_at"]), id=d["id"])


def audit_from(d: dict) -> AuditEntry:
    return AuditEntry(d["actor"], d["action"], d["target"], d["result"], d.get("reason", ""), _dt(d["at"]))


def event_from(d: dict) -> Event:
    return Event(type=d["type"], source=d["source"], subjects=tuple(d.get("subjects", ())),
                 payload=d.get("payload", {}), sensitivity=d.get("sensitivity", "internal"),
                 depth=d.get("depth", 0), correlation_id=d["correlation_id"],
                 causation_id=d.get("causation_id"), occurred_at=_dt(d["occurred_at"]), id=d["id"])


class Journal:
    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        self._lock = threading.RLock()
        self._saved: dict[tuple[str, str], str] = {}     # what each record held when last written
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)
        for t in APPEND_ONLY:
            self.db.execute(f"CREATE TRIGGER IF NOT EXISTS {t}_no_delete BEFORE DELETE ON {t} "
                            f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")
            want = _update_guard(t)
            have = self.db.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?",
                                   (f"{t}_no_update",)).fetchone()
            if have is None or have[0] != want:           # a database made before erasures (ADR-0027): replace it
                with self.together():
                    self.db.execute(f"DROP TRIGGER IF EXISTS {t}_no_update")
                    self.db.execute(want)
        for t in ERASURE_LEDGERS:
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")

    # -- append-only --------------------------------------------------------
    def put_fact(self, f: Fact) -> None:
        with self._lock:
            self.db.execute("INSERT INTO facts (id, body) VALUES (?, ?)", (f.id, dumps(f)))

    def put_audit(self, a: AuditEntry) -> None:
        with self._lock:
            self.db.execute("INSERT INTO audit (body) VALUES (?)", (dumps(a),))

    def put_event(self, e: Event) -> None:
        with self._lock:
            self.db.execute("INSERT INTO events (id, type, body) VALUES (?, ?, ?)", (e.id, e.type, dumps(e)))

    def facts(self) -> list[Fact]:
        return [fact_from(json.loads(b)) for (b,) in self.db.execute(
            "SELECT body FROM facts WHERE body NOT LIKE ? ORDER BY seq", (TOMBSTONE + "%",))]

    def audit(self) -> list[AuditEntry]:
        return [audit_from(json.loads(b)) for (b,) in self.db.execute(
            "SELECT body FROM audit WHERE body NOT LIKE ? ORDER BY seq", (TOMBSTONE + "%",))]

    def events(self, limit: int | None = None) -> list[Event]:
        rows = list(self.db.execute("SELECT body FROM events WHERE body NOT LIKE ? ORDER BY seq", (TOMBSTONE + "%",)))
        if limit is not None:
            rows = rows[-limit:]
        return [event_from(json.loads(b)) for (b,) in rows]

    # -- mutable records ------------------------------------------------------
    def put_record(self, kind: str, rid: str, obj: Any) -> None:
        body = dumps(obj)
        with self._lock:
            if self._saved.get((kind, rid)) == body:         # nothing changed: every message saves everything
                return
            self.db.execute("INSERT INTO records (kind, id, body) VALUES (?, ?, ?) "
                            "ON CONFLICT(kind, id) DO UPDATE SET body = excluded.body", (kind, rid, body))
            self._saved[(kind, rid)] = body

    @contextlib.contextmanager
    def together(self):
        """Many records in one write to the disk: all of them are saved or none, and it takes one wait."""
        with self._lock:
            if self.db.in_transaction:
                yield
                return
            self.db.execute("BEGIN")
            before = dict(self._saved)
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                self._saved = before
                raise

    def delete_record(self, kind: str, rid: str) -> None:
        """Mutable records only (e.g. a deleted photo). The append-only ledgers can't be deleted from."""
        with self._lock:
            self.db.execute("DELETE FROM records WHERE kind = ? AND id = ?", (kind, rid))
            self._saved.pop((kind, rid), None)

    def records(self, kind: str) -> list[dict]:
        return [json.loads(b, object_hook=lambda d: _dt(d) if "__dt__" in d else d)
                for (b,) in self.db.execute("SELECT body FROM records WHERE kind = ? ORDER BY rowid", (kind,))]

    # -- erasure (ADR-0027) -----------------------------------------------------
    def erase(self, erasure_id: str, record: dict, matches: Callable[[str], bool],
              redact: Callable[[Any], Any]) -> dict[str, int]:
        """In one write: record the erasure, tombstone every ledger row `matches` finds, and redact matching mutable
        records (`redact` takes the decoded record and returns it cleaned). `record` must hold no erased content.
        Returns how many rows of each kind were changed."""
        counts: dict[str, int] = {}
        with self.together():
            self.db.execute("INSERT INTO erasures (id, body) VALUES (?, ?)", (erasure_id, dumps(record)))
            for t in APPEND_ONLY:
                hit = [seq for seq, body in self.db.execute(f"SELECT seq, body FROM {t} WHERE body NOT LIKE ?",  # noqa: S608
                                                            (TOMBSTONE + "%",)) if matches(body)]
                for seq in hit:
                    self.db.execute("INSERT INTO erased_rows (erasure, tbl, row) VALUES (?, ?, ?)",
                                    (erasure_id, t, seq))
                    self.db.execute(f"UPDATE {t} SET body = ? WHERE seq = ?",  # noqa: S608 (APPEND_ONLY names)
                                    (tombstone(erasure_id), seq))
                counts[t] = len(hit)
            n = 0
            for kind, rid, body in list(self.db.execute("SELECT kind, id, body FROM records")):
                if not matches(body):
                    continue
                clean = dumps(redact(json.loads(body, object_hook=lambda d: _dt(d) if "__dt__" in d else d)))
                self.db.execute("UPDATE records SET body = ? WHERE kind = ? AND id = ?", (clean, kind, rid))
                self._saved[(kind, rid)] = clean          # the cache of what was written mustn't keep it either
                n += 1
            counts["records"] = n
        return counts

    def still_mentioning(self, matches: Callable[[str], bool]) -> list[str]:
        """Where anything that `matches` is still stored: "facts", "records:<kind>", ... (for the erasure report)."""
        out = [t for t in APPEND_ONLY
               if any(matches(b) for (b,) in self.db.execute(f"SELECT body FROM {t}"))]  # noqa: S608 (fixed names)
        out += sorted({f"records:{k}" for k, b in self.db.execute("SELECT kind, body FROM records") if matches(b)})
        return out

    def erasures(self) -> list[dict]:
        return [json.loads(b, object_hook=lambda d: _dt(d) if "__dt__" in d else d)
                for (b,) in self.db.execute("SELECT body FROM erasures ORDER BY seq")]

    def backup_to(self, path: str) -> None:
        """Consistent copy while running (for the nightly backup job)."""
        dest = sqlite3.connect(path)
        with self._lock:
            self.db.backup(dest)
        dest.close()
