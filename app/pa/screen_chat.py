"""The conversation as the screens show it, kept once on the server so every device shows the same one (ADR-0030).

Arthur's memory (app/pa/conversation.py) keeps short, flattened turns for the models. This keeps what was on screen,
line breaks included, for the person to read again on another device. It never goes to a model. The newest KEEP
messages per person are kept, in the server's own database, and an erasure (ADR-0027) cleans them too.
"""
from __future__ import annotations

import re
import secrets
import threading
from collections.abc import Callable
from datetime import datetime, timezone

KEEP = 60
SAID_CHARS = 2000
REPLY_CHARS = 6000
SOURCES = ("text", "voice", "page")
CLIENT_ID = re.compile(r"[A-Za-z0-9-]{6,40}")


class ScreenChat:
    def __init__(self) -> None:
        self.items: dict[str, list[dict]] = {}
        self._lock = threading.RLock()

    def add(self, person: str, said: str, reply: str, *, source: str = "text", mid: str = "",
            approvals: list[str] | None = None) -> list[str]:
        """One exchange. `mid` is the id the screen already gave its own copy of the message, so that screen
        recognises it when it comes back. Returns the ids added."""
        now = datetime.now(timezone.utc).isoformat()
        source = source if source in SOURCES else "text"
        new = []
        with self._lock:
            items = self.items.setdefault(person, [])
            if said.strip():
                if not CLIENT_ID.fullmatch(mid or "") or any(m["id"] == mid for m in items):
                    mid = "u-" + secrets.token_hex(6)
                new.append({"id": mid, "role": "user", "source": source, "at": now, "text": said.strip()[:SAID_CHARS]})
            if reply.strip():
                new.append({"id": "a-" + secrets.token_hex(6), "role": "arthur", "source": source, "at": now,
                            "text": reply.strip()[:REPLY_CHARS], "approvals": list(approvals or [])})
            items.extend(new)
            del items[:-KEEP]
        return [m["id"] for m in new]

    def of(self, person: str) -> list[dict]:
        with self._lock:
            return [dict(m) for m in self.items.get(person, ())]

    def redact(self, clean: Callable[[object], object]) -> None:
        with self._lock:
            cleaned = clean(self.items)
            if cleaned is not self.items:
                self.items = cleaned     # type: ignore[assignment]

    def people(self) -> list[str]:
        return sorted(self.items)

    def dump(self, person: str) -> dict:
        return {"person": person, "items": self.of(person)}

    def load(self, record: dict) -> None:
        if record.get("person"):
            self.items[record["person"]] = list(record.get("items") or [])[-KEEP:]


def attach(org) -> ScreenChat:
    org.screen_chat = chat = ScreenChat()
    journal = getattr(org, "journal", None)
    if journal is not None:
        for d in journal.records("screen_chat"):
            chat.load(d)

    def save(j) -> None:
        for p in chat.people():
            j.put_record("screen_chat", p, chat.dump(p))
    org.savers.append(save)
    return chat


def recorded(state, person: str, said: str, source: str, mid: str, kept_reply: str | None, fn, *args) -> dict:
    """Run one screen turn (with the floor) and keep it. `kept_reply` replaces the words that are kept when the real
    ones must not be (a page that was read is never stored unless the person asks)."""
    org = getattr(state, "org", None)
    chat = getattr(org, "screen_chat", None)
    if chat is None:
        return fn(*args)

    def waiting() -> list[str]:
        return [r.id for r in org.desk.pending() if org.desk.access.can(person, r.needs)]
    before = set(waiting())
    out = fn(*args)
    reply = "\n\n".join(m for m in out.get("messages") or [] if m) or "Done."
    ids = chat.add(person, said, kept_reply if kept_reply is not None else reply, source=source, mid=mid,
                   approvals=[r for r in waiting() if r not in before])
    if org.journal is not None:
        org.journal.put_record("screen_chat", person, chat.dump(person))
    pulse = getattr(state, "pulse", None)
    if pulse is not None:
        pulse.bump()                    # the person's other devices fetch it now
    return {**out, "chat": ids}
