"""How sure we are that it is really them, for the request being handled (ADR-0023).

A video or a mask can pass a face check on an ordinary camera. So a session that began with a face may look around,
talk, draft and stop things, but whatever lets something out or hands over power needs a passkey or the password from
the last 15 minutes. The web layer sets `weak` for such a request; it travels with the work onto its turn (Floor
copies the context), and the few places that matter call `need_strong()` before they change anything.

Chat messages and scheduled jobs are never weak: they don't come from a face session.
"""
from __future__ import annotations

from contextvars import ContextVar

weak: ContextVar[bool] = ContextVar("signed_in_by_face_only", default=False)
WORDS = "This needs your passkey or password from the last 15 minutes, because you signed in with your face."


class NeedsConfirm(Exception):
    """Nothing was changed. The same request works after the person confirms (HTTP 428)."""

    def __init__(self, what: str = "") -> None:
        self.what = what
        super().__init__(WORDS)


def need_strong(what: str = "") -> None:
    if weak.get():
        raise NeedsConfirm(what)
