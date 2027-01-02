"""Wires memory by meaning (ADR-0030): the index, its scheduler job and the founder's "memory status".

  memory status        how many records are searchable by meaning, by model and route, and what is waiting

Every two minutes a few new or changed records are embedded through the router (local routes first; session and
participant records on local routes only). Recall (app/pa/recall.py) then finds records by their words and by
their meaning. MEMORY_BY_MEANING=0 switches it off: recall goes back to words only.
"""
from __future__ import annotations

from datetime import time, timedelta, timezone

from app.pa.recall import memory_items
from app.pa.semantic import PER_TICK, SemanticIndex
from app.workflows.scheduler import Job

IST = timezone(timedelta(hours=5, minutes=30))
EVERY = timedelta(minutes=2)
WAITING_WORDS = {"new": "new", "changed": "changed since", "model": "to embed again after a model change"}


def _number(env: dict[str, str], name: str, default, kind=int):
    try:
        return kind(env[name]) if env.get(name) else default
    except ValueError:
        return default


def attach_memory(org, env: dict[str, str]) -> None:
    if env.get("MEMORY_BY_MEANING", "1") == "0":
        org.semantic = None
        return
    index = SemanticIndex(getattr(org, "journal", None), per_tick=_number(env, "MEMORY_INDEX_PER_TICK", PER_TICK),
                          min_similarity=_number(env, "MEMORY_MIN_SIMILARITY", None, float))
    org.semantic = index

    def tick(now) -> None:
        if getattr(org, "semantic", None) is index:
            index.sync(org.router, lambda: memory_items(org))
    org.scheduler.add(Job("memory_index", time(0, 0), tick, every=EVERY))

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip(" ?.!/")
        if low not in ("memory status", "memory index", "memory index status"):
            return None
        if not org.access.can(person, "decisions.founder"):
            return "Only the founder can see how my memory is indexed."
        return status_text(index.status(org.router, memory_items(org)))

    org.dispatcher.handlers.append(handler)


def status_text(s: dict) -> str:
    lines = [f"Memory by meaning: {s['indexed']} of {s['records']} record(s) searchable by meaning."]
    for (model, route), n in sorted(s["by"].items(), key=lambda kv: -kv[1]):
        lines.append(f"- {n} with {model or 'an unnamed model'} ({route})")
    w = s["waiting"]
    queued = [f"{w[k]} {word}" for k, word in WAITING_WORDS.items() if w.get(k)]
    if queued:
        lines.append(f"Waiting to be indexed: {', '.join(queued)}. A few go every two minutes.")
    if w.get("no_route"):
        lines.append(f"{w['no_route']} record(s) have no model allowed to read them right now (session and "
                     "participant records need the local model), so I find those by their words only.")
    if not s["records"]:
        lines.append("Nothing to index yet.")
    elif not queued and not w.get("no_route"):
        lines.append("Everything is indexed.")
    if s["resting"]:
        lines.append("Paused for a few minutes after a failed try: " + ", ".join(s["resting"]) + " records.")
    if s["last_run"]:
        from datetime import datetime
        lines.append(f"Last indexing run: {datetime.fromisoformat(s['last_run']).astimezone(IST):%d %b %H:%M}.")
    return "\n".join(lines)
