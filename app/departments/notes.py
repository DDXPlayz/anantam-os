"""Meeting notes and the shared programme context.

- "programme: <what we do now>" (after a yes) becomes the founder-verified programme description that every
  department uses. When it changes, everyone is informed (event "programme.updated").
- "notes: <meeting notes>" (typed, pasted or a voice note) is summarised by a free model into decisions to
  confirm and items for each department's backlog. Nothing in the notes is acted on without a person.
"""
from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.core.facts import Sensitivity
from app.plain import minutes
from app.router.policy import CallResult, Priority, Router

DEPARTMENTS = ("social", "outreach", "partnerships", "opportunities", "strategy", "programme", "other")

SUMMARY_PROMPT = """You turn meeting notes from a nonprofit into structured items.
Return JSON only: {"summary": "<2 sentences>", "decisions": ["<decision stated in the notes>"],
"items": [{"department": "social|outreach|partnerships|opportunities|strategy|programme|other", "item": "<one line>"}]}
Only include decisions the notes clearly state as decided. Never add anything that is not in the notes.
Programme items are ideas for the founder to consider, never schedules or assignments."""


@dataclass
class BacklogItem:
    department: str
    text: str
    source: str
    status: str = "open"                 # open, used, dropped
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: secrets.token_hex(4))


@dataclass
class NoteResult:
    summary: str
    decisions: list[str]
    items: list[BacklogItem]
    by_rules: bool = False                # sorted without AI: said to the person, and the wording is the notes' own


def _parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def by_rules(notes: str, source: str) -> NoteResult:
    """No AI available: decisions, jobs and open questions are told apart by their words (app/plain/minutes.py)."""
    m = minutes.read(notes)
    rest = [f"Open question: {x}" for x in m.open] + m.said + m.decisions[5:]
    items = [BacklogItem(minutes.department(x), x[:300], source) for x in (m.todo + rest)[:minutes.MOST_ITEMS]]
    m.left_out += max(0, len(m.todo + rest) - minutes.MOST_ITEMS)
    return NoteResult(m.summary()[:1800], [d[:300] for d in m.decisions[:5]], items, by_rules=True)


def summarise(router: Router | None, notes: str, source: str) -> NoteResult:
    if router is None:
        return by_rules(notes, source)
    res = router.call("summarise", Sensitivity.CONFIDENTIAL, {"messages": [
        {"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": notes[:12000]}],
        "max_tokens": 900}, priority=Priority.INTERACTIVE)
    data = _parse(res.output) if isinstance(res, CallResult) and isinstance(res.output, str) else None
    if data is None:
        return by_rules(notes, source)
    items = []
    for it in data.get("items", []) or []:
        if isinstance(it, dict) and str(it.get("item", "")).strip():
            dept = str(it.get("department", "other")).lower()
            items.append(BacklogItem(dept if dept in DEPARTMENTS else "other", str(it["item"])[:300], source))
    decisions = [str(d)[:300] for d in (data.get("decisions") or []) if str(d).strip()]
    return NoteResult(str(data.get("summary", ""))[:600], decisions[:5], items[:30])
