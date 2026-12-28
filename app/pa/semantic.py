"""Memory by meaning: a vector index over what Arthur remembers, kept in the server's own database (ADR-0030).

Every record recall can find (facts, decisions, preferences, meeting notes, track record, session reports, critic
notes, finished work and goal steps, partners, leads, opportunities, conversation summaries) gets an embedding
through the router's "embed" capability. The index holds, per record: its id, kind, source, data class, the
embedding model and route that made the vector, the vector itself (float32) and a hash of the text it was made
from. It never holds the text.

  - Incremental: a scheduler job embeds what is new or changed, a few records a tick, off the reply path (the
    router steps aside while it waits). A record that's gone loses its vector on the next tick.
  - Data classes hold: each record is embedded with its own class, so session reports and anything about
    participants only ever reach Anantam's own machines. With no allowed route, the record stays keyword-only.
  - Models are kept apart: a question is compared only with vectors of the model that embedded it. When a route's
    model changes, its records are embedded again; records a cloud route embedded move to the local model when
    one is back.
  - Erasure (ADR-0027) deletes the vectors of every record that named the participant, at once.
"""
from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import numpy as np

from app.core.facts import Sensitivity
from app.router.policy import LOCAL_PROVIDERS, CallResult, Priority

CAPABILITY = "embed"
PER_TICK = 32                 # records embedded per scheduler tick at most
BATCH = 16                    # records per embedding call
QUERY_TIMEOUT = 5.0           # seconds a question waits for its own embedding; then words alone answer it
BACKOFF = timedelta(minutes=10)    # after a failed call, that data class waits this long
QUERY_CACHE = 128
# Below this, "similar" means nothing. Models spread their scores differently (bge-base packs unrelated texts
# around 0.6, nomic-embed-text around 0.4), so the floor is the model's own; MEMORY_MIN_SIMILARITY overrides it.
SIM_FLOORS = {"bge": 0.7, "nomic": 0.55}
SIM_FLOOR = 0.6
SIM_BAND = 0.12               # and no further than this below the best match

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_vectors (item TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL,
    data_class TEXT NOT NULL, model TEXT NOT NULL, route TEXT NOT NULL, dim INTEGER NOT NULL, vector BLOB NOT NULL,
    text_hash TEXT NOT NULL, at TEXT NOT NULL);
"""


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class Item:
    """One record as the index sees it. `text` is embedded, never stored."""
    id: str
    kind: str
    source: str
    data_class: Sensitivity
    text: str

    @property
    def hash(self) -> str:
        return text_hash(self.text)


@dataclass
class Row:
    kind: str
    source: str
    data_class: Sensitivity
    model: str
    route: str
    vector: np.ndarray          # unit length, float32
    hash: str
    at: str


def _unit(v) -> np.ndarray | None:
    a = np.asarray(v, dtype=np.float32)
    n = float(np.linalg.norm(a))
    return a / n if a.ndim == 1 and a.size and np.isfinite(n) and n > 0 else None


class SemanticIndex:
    def __init__(self, journal=None, *, per_tick: int = PER_TICK, batch: int = BATCH,
                 min_similarity: float | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self.journal = journal
        self.db = journal.db if journal is not None else sqlite3.connect(":memory:", check_same_thread=False,
                                                                          isolation_level=None)
        self._lock = threading.RLock()
        self.per_tick, self.batch = max(1, per_tick), max(1, min(batch, 64))
        self.min_similarity = min_similarity
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.rows: dict[str, Row] = {}
        self.generation = 0                   # goes up on every erasure: an embedding made before it is dropped
        self.resting: dict[Sensitivity, datetime] = {}
        self.last_run = ""
        self.last_error = ""
        self._spaces: dict[str, tuple[list[str], np.ndarray]] = {}
        self._queries: OrderedDict[tuple, tuple[str, np.ndarray]] = OrderedDict()
        with self._lock:
            self.db.executescript(SCHEMA)
            self.db.execute("PRAGMA secure_delete = ON")       # a deleted vector is overwritten on disk, not just freed
            self._load()

    # -- storage -------------------------------------------------------------------------------------------------
    def _load(self) -> None:
        for item, kind, source, cls, model, route, dim, blob, h, at in self.db.execute(
                "SELECT item, kind, source, data_class, model, route, dim, vector, text_hash, at FROM memory_vectors"):
            v = np.frombuffer(blob, dtype=np.float32)
            if v.size != dim:
                continue                                       # a damaged row: it is embedded again
            try:
                self.rows[item] = Row(kind, source, Sensitivity(cls), model, route, v, h, at)
            except ValueError:
                continue

    @contextlib.contextmanager
    def _write(self):
        if self.journal is not None:
            with self.journal.together():
                yield
            return
        with self._lock:
            self.db.execute("BEGIN")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def _store(self, got: dict[str, Row]) -> None:
        with self._write():
            for item, r in got.items():
                self.db.execute(
                    "INSERT INTO memory_vectors (item, kind, source, data_class, model, route, dim, vector, text_hash,"
                    " at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(item) DO UPDATE SET kind = excluded.kind,"
                    " source = excluded.source, data_class = excluded.data_class, model = excluded.model,"
                    " route = excluded.route, dim = excluded.dim, vector = excluded.vector,"
                    " text_hash = excluded.text_hash, at = excluded.at",
                    (item, r.kind, r.source, r.data_class.value, r.model, r.route, int(r.vector.size),
                     r.vector.astype(np.float32).tobytes(), r.hash, r.at))
        self.rows.update(got)
        self._spaces.clear()

    def _delete(self, ids: Iterable[str]) -> int:
        ids = [i for i in ids if i in self.rows]
        if not ids:
            return 0
        with self._write():
            self.db.executemany("DELETE FROM memory_vectors WHERE item = ?", [(i,) for i in ids])
        for i in ids:
            self.rows.pop(i, None)
        self._spaces.clear()
        return len(ids)

    # -- which model, which route ----------------------------------------------------------------------------------
    @staticmethod
    def models(router) -> dict[str, str]:
        got = getattr(router, "embed_models", None)
        return got if isinstance(got, dict) else {}

    @staticmethod
    def _routes(router, cls: Sensitivity, priority: Priority = Priority.BATCH) -> list:
        """The routes the router would try for this data class, in its order (it enforces the data-class rules)."""
        if router is None:
            return []
        try:
            got = router.candidates(CAPABILITY, cls, priority)
        except Exception:
            return []
        adapters = getattr(router, "adapters", {})
        if not isinstance(got, list):
            return []
        return [r for r in got if not isinstance(adapters, dict) or r.provider in adapters]

    def target(self, router, cls: Sensitivity) -> tuple[str, str, bool] | None:
        """(route, model, local) the next embedding of this class would come from, or None: no allowed route."""
        routes = self._routes(router, cls)
        if not routes:
            return None
        r = routes[0]
        return r.name, self.models(router).get(r.name, ""), r.provider in LOCAL_PROVIDERS

    def _is_local(self, router, route: str) -> bool:
        r = getattr(router, "routes", {}).get(route) if isinstance(getattr(router, "routes", None), dict) else None
        return r is not None and r.provider in LOCAL_PROVIDERS

    def stale(self, router, row: Row, target: tuple[str, str, bool] | None) -> bool:
        """Its model is no longer configured on any route, the route that made it now has another model, or a cloud
        route made it and a local one is back."""
        configured = set(self.models(router).values())
        if configured and row.model not in configured:
            return True
        if not target or not target[1] or row.model == target[1]:
            return False
        return row.route == target[0] or (target[2] and not self._is_local(router, row.route))

    def plan(self, router, items: list[Item]) -> dict[str, list[Item]]:
        """What waits: "new", "changed", "model" (embedded again after a model change), and "no_route" (records
        whose data class has no allowed route now: found by words only until one is back)."""
        out: dict[str, list[Item]] = {"new": [], "changed": [], "model": [], "no_route": []}
        targets: dict[Sensitivity, tuple[str, str, bool] | None] = {}
        for it in items:
            if it.data_class not in targets:
                targets[it.data_class] = self.target(router, it.data_class)
            t = targets[it.data_class]
            row = self.rows.get(it.id)
            if row is not None and row.hash == it.hash and not self.stale(router, row, t):
                continue
            if t is None:
                out["no_route"].append(it)
            else:
                out["new" if row is None else "changed" if row.hash != it.hash else "model"].append(it)
        return out

    # -- indexing (a scheduler tick) -----------------------------------------------------------------------------
    def sync(self, router, collect: Callable[[], list[Item]]) -> dict[str, int]:
        """One tick: drop vectors of records that are gone, then embed up to `per_tick` waiting records."""
        now = self.clock()
        self.last_run = now.isoformat()
        items = collect()
        removed = self._delete(set(self.rows) - {i.id for i in items})
        plan = self.plan(router, items)
        todo = [i for k in ("new", "changed", "model") for i in plan[k]]
        by_class: dict[Sensitivity, list[Item]] = {}
        for it in todo:
            if self.resting.get(it.data_class, now) <= now:
                by_class.setdefault(it.data_class, []).append(it)
        done, left = 0, self.per_tick
        for cls in sorted(by_class, key=lambda c: c.rank, reverse=True):      # children's records first: local
            waiting = by_class[cls]
            while waiting and left > 0:
                chunk, waiting = waiting[:min(self.batch, left)], waiting[min(self.batch, left):]
                left -= len(chunk)
                got = self._embed(router, cls, chunk, collect)
                if got is None:
                    break
                done += got
        return {"indexed": done, "removed": removed, "waiting": len(todo) - done + len(plan["no_route"])}

    def _embed(self, router, cls: Sensitivity, chunk: list[Item], collect: Callable[[], list[Item]]) -> int | None:
        if not self._routes(router, cls):
            return None
        gen = self.generation
        res = router.call(CAPABILITY, cls, {"embed": [i.text for i in chunk], "task": "document"},
                          priority=Priority.BATCH)
        vectors, model = self._vectors_of(res, len(chunk))
        if vectors is None:
            self.resting[cls] = self.clock() + BACKOFF
            self.last_error = getattr(res, "reason", "unexpected embeddings")[:200]
            return None
        if gen != self.generation:
            return 0                       # an erasure ran while we waited: what we were sent may name them
        now = self.clock()
        current = {i.id: i.hash for i in collect()}                # anything may have changed while we waited
        got = {}
        for it, v in zip(chunk, vectors, strict=True):
            unit = _unit(v)
            if unit is not None and current.get(it.id) == it.hash:
                got[it.id] = Row(it.kind, it.source, it.data_class, model, res.route, unit, it.hash, now.isoformat())
        if got:
            self._store(got)
        return len(got)

    @staticmethod
    def _vectors_of(res, n: int) -> tuple[list | None, str]:
        out = res.output if isinstance(res, CallResult) else None
        if not isinstance(out, dict) or not isinstance(out.get("vectors"), list) or len(out["vectors"]) != n:
            return None, ""
        return out["vectors"], str(out.get("model") or res.model)

    # -- searching ---------------------------------------------------------------------------------------------------
    def floor(self, model: str) -> float:
        if self.min_similarity is not None:
            return self.min_similarity
        return next((f for name, f in SIM_FLOORS.items() if name in model.lower()), SIM_FLOOR)

    def similar(self, router, query: str, cls: Sensitivity = Sensitivity.INTERNAL) -> tuple[dict[str, float], float]:
        """How close each indexed record is to the question (cosine), and the floor below which it means nothing.
        Empty when nothing is indexed, no allowed route answers, or an erasure ran meanwhile."""
        if not self.rows or not query.strip():
            return {}, 1.0
        t = self.target(router, cls)
        if t is None or (t[1] and not any(r.model == t[1] for r in self.rows.values())):
            return {}, 1.0                 # nothing indexed in the model that would embed the question
        key = (cls, t[1], " ".join(query.split())[:500])
        hit = self._queries.get(key)
        if hit is None:
            gen = self.generation
            res = router.call(CAPABILITY, cls, {"embed": [key[2]], "task": "query", "timeout": QUERY_TIMEOUT},
                              priority=Priority.DEADLINE)
            vectors, model = self._vectors_of(res, 1)
            unit = _unit(vectors[0]) if vectors else None
            if unit is None or gen != self.generation:
                return {}, 1.0
            hit = (model, unit)
            self._queries[key] = hit
            while len(self._queries) > QUERY_CACHE:
                self._queries.popitem(last=False)
        model, q = hit
        ids, matrix = self._space(model, q.size)
        if not ids:
            return {}, 1.0
        sims = matrix @ q
        return {i: float(s) for i, s in zip(ids, sims, strict=True)}, self.floor(model)

    def _space(self, model: str, dim: int) -> tuple[list[str], np.ndarray]:
        key = f"{model}|{dim}"
        if key not in self._spaces:
            ids = [i for i, r in self.rows.items() if r.model == model and r.vector.size == dim]
            self._spaces[key] = (ids, np.stack([self.rows[i].vector for i in ids]) if ids else np.zeros((0, dim)))
        return self._spaces[key]

    # -- erasure (ADR-0027) ------------------------------------------------------------------------------------------
    def erase(self, ids: Iterable[str]) -> int:
        self.generation += 1
        self._queries.clear()              # questions are kept in memory only, and may have named them
        return self._delete(set(ids))

    def forget(self, items: list[Item], mentions: Callable[[str], bool], also: Iterable[str] = ()) -> int:
        """Delete the vectors of every record whose text names them (and of `also`, e.g. the erased facts)."""
        return self.erase({i.id for i in items if mentions(i.text)} | set(also))

    # -- what the founder sees ---------------------------------------------------------------------------------------
    def status(self, router, items: list[Item]) -> dict:
        plan = self.plan(router, items)
        waiting = {i.id for k in plan.values() for i in k}
        current = [i for i in items if i.id in self.rows and i.id not in waiting]
        by: dict[tuple[str, str], int] = {}
        for it in current:
            r = self.rows[it.id]
            by[(r.model, r.route)] = by.get((r.model, r.route), 0) + 1
        return {"records": len(items), "indexed": len(current), "by": by,
                "waiting": {k: len(v) for k, v in plan.items()}, "last_run": self.last_run,
                "last_error": self.last_error,
                "resting": sorted(c.value for c, until in self.resting.items() if until > self.clock())}
