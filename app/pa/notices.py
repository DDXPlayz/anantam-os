"""Messages for people with no chat linked (ADR-0019).

Someone who only signs in to the dashboard has no Telegram or WhatsApp to send to. Their messages (the critic's notes,
a partner brief, the weekly report, a result they asked for) used to be dropped without a trace. They are kept here,
saved with everything else, and shown on the screens until they are read.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone

KEEP = 100                      # per person; the oldest read ones go first


@dataclass
class Notice:
    person: str
    text: str
    buttons: list[list[str]] = field(default_factory=list)       # [id, title]
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    read: bool = False
    id: str = field(default_factory=lambda: secrets.token_hex(4))


class Notices:
    def __init__(self) -> None:
        self.items: list[Notice] = []

    def add(self, person: str, text: str, buttons: list | None = None) -> Notice:
        n = Notice(person, text[:6000], [[b.id, b.title] for b in buttons or []])
        self.items.append(n)
        mine = [x for x in self.items if x.person == person]
        for old in sorted(mine, key=lambda x: (not x.read, x.at))[:max(0, len(mine) - KEEP)]:
            self.items.remove(old)
        return n

    def of(self, person: str, *, unread: bool = False) -> list[Notice]:
        return [n for n in self.items if n.person == person and not (unread and n.read)]

    def mark_read(self, person: str, nid: str | None = None) -> int:
        hit = [n for n in self.of(person, unread=True) if nid is None or n.id == nid]
        for n in hit:
            n.read = True
        return len(hit)
