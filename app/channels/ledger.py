"""One line in the database for every outreach email and social post, written before it leaves (ADR-0023).

The computer can die, or the connection drop, between the mail server taking an email and the lead being saved.
Without this, the next run would find the lead unsent and write to them again. With it, an email is known by its key
("this lead, first email"), and a key is used once:

  sending   about to leave, or left: after a restart nobody can tell which, so it is never sent again by itself
  sent      the mail server took it
  unsure    the connection broke while the server was answering; treated as sent, and the founder is told

An email the server refused is taken off the list, so it can be tried again. Social posts use a list of their own, with
the same rules: the key is the approved draft and the platform.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

KIND = "email_out"
KEEP = timedelta(days=120)


class SendLedger:
    def __init__(self, journal=None, kind: str = KIND) -> None:
        self.journal, self.kind = journal, kind
        self.entries: dict[str, dict] = {}
        self.here: set[str] = set()                       # leaving right now, in this run of the program
        if journal is None:
            return
        old = (datetime.now(timezone.utc) - KEEP).isoformat()
        for d in journal.records(kind):
            if d["state"] == "sent" and d["at"] < old:
                journal.delete_record(kind, d["key"])
            else:
                self.entries[d["key"]] = d

    def begin(self, key: str, **about) -> bool:
        """Write it down, then it may leave. False: this email already left, or may have."""
        if key in self.entries:
            return False
        self._put({"key": key, "state": "sending", "at": datetime.now(timezone.utc).isoformat(), **about})
        self.here.add(key)
        return True

    def left(self, key: str, *, sure: bool = True, **about) -> dict:
        self.here.discard(key)
        d = dict(self.entries[key], state="sent" if sure else "unsure", **about)
        self._put(d)
        return d

    def refused(self, key: str) -> None:
        self.here.discard(key)
        self.entries.pop(key, None)
        if self.journal is not None:
            self.journal.delete_record(self.kind, key)

    def get(self, key: str) -> dict | None:
        return self.entries.get(key)

    def leaving(self, key: str) -> bool:
        return key in self.here

    def _put(self, d: dict) -> None:
        if self.journal is not None:
            self.journal.put_record(self.kind, d["key"], d)     # on the disk before this returns (synchronous=FULL)
        self.entries[d["key"]] = d
