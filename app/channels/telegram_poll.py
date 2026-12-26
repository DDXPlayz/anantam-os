"""Telegram long polling: the PA works with only a bot token (no domain, no HTTPS, no server).

Used when TELEGRAM_MODE=polling (for running on the founder's PC, or before the domain exists).
On the Oracle server the webhook is used instead.
"""
from __future__ import annotations

from concurrent.futures import Future

import httpx

from app.channels.telegram import parse_update


MENU = [("help", "What I can do"), ("status", "Where things stand"), ("jobs", "Your jobs, step by step"),
        ("dashboard", "A sign-in link to the dashboard"), ("leads", "The leads pipeline"),
        ("team", "Who's on the team")]


def set_commands(token: str, http: httpx.Client) -> bool:
    """Show the main commands in Telegram's menu button, so nobody has to remember them."""
    try:
        r = http.post(f"https://api.telegram.org/bot{token}/setMyCommands",
                      json={"commands": [{"command": c, "description": d} for c, d in MENU]})
    except httpx.HTTPError:
        return False
    return r.status_code == 200


CONFLICTS_TO_STOP = 2         # 409s in a row before polling stops (one can be a restart race)


class TelegramPoller:
    def __init__(self, token: str, handle, *, client: httpx.Client | None = None, take_over: bool = False) -> None:
        self.token = token
        self.take_over = take_over              # TELEGRAM_TAKE_OVER=1: remove another copy's webhook and poll
        self.stopped: str | None = None         # why polling stopped for good (another copy has the bot)
        self.conflicts = 0
        self.handle = handle                    # callable(InboundMessage) -> None, or a Future when it takes time
        self.http = client or httpx.Client(timeout=40)
        self.offset: int | None = None          # the first update Telegram should still keep for us
        self.open: dict[int, Future] = {}       # updates being answered: kept until done, so a crash loses none
        self.taken: set[int] = set()            # updates already handed over that Telegram will show again
        self.last = -1
        self.errors = 0                         # failures in a row reaching Telegram; 0 again once it answers
        self.handler_errors: list[str] = []     # messages our own code could not handle

    def start(self) -> bool:
        """Polling and webhooks are exclusive in Telegram. A webhook that is set belongs to another copy of Arthur
        (normally the server): stop instead of taking its messages, unless take_over. Then register the menu.
        False when Telegram can't be reached yet (the PC often starts before its network does): try again."""
        try:
            info = self.http.post(f"https://api.telegram.org/bot{self.token}/getWebhookInfo", json={})
        except httpx.HTTPError:
            self.errors += 1
            return False
        if info.status_code != 200:
            self.errors += 1
            return False
        try:
            result = info.json().get("result")
        except (ValueError, AttributeError):
            result = None
        hook = result.get("url") if isinstance(result, dict) else ""
        if hook and not self.take_over:
            self.stopped = ("Telegram polling stopped: this bot has a webhook, so another copy of Arthur (probably the "
                            "server) receives its messages. Only one copy may run. To move the bot here on purpose, "
                            "set TELEGRAM_TAKE_OVER=1 and restart.")
            return False
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/deleteWebhook", json={})
        except httpx.HTTPError:
            self.errors += 1
            return False
        if r.status_code != 200:
            self.errors += 1
            return False
        set_commands(self.token, self.http)
        self.errors = 0
        return True

    @property
    def pause_seconds(self) -> float:
        """How long to wait before asking again: nothing when it works, up to a minute while it doesn't. While an
        answer is open Telegram returns at once with the same message, so a short breath."""
        if self.open and not self.errors:
            return 1.0
        return min(60.0, 5.0 * 2 ** (self.errors - 1)) if self.errors else 0.0

    def poll_once(self, wait_seconds: int = 25) -> int:
        self._settle()
        body: dict = {"timeout": wait_seconds, "allowed_updates": ["message", "edited_message", "callback_query"]}
        if self.offset is not None:
            body["offset"] = self.offset
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/getUpdates", json=body)
        except httpx.HTTPError:
            self.errors += 1
            return 0
        if r.status_code == 409:
            # Another getUpdates (a second copy of Arthur) or a webhook has the bot. Don't fight over messages.
            self.conflicts += 1
            self.errors += 1
            if self.conflicts >= CONFLICTS_TO_STOP:
                self.stopped = ("Telegram polling stopped: Telegram says another copy of Arthur is reading this bot "
                                f"(409 conflict: {r.text[:120]}). Only one copy may run: stop the other one (the PC "
                                "app or the server), then restart this one.")
            return 0
        if r.status_code != 200:
            self.errors += 1
            return 0
        self.conflicts = 0
        try:
            updates = list(r.json().get("result") or [])
        except (ValueError, AttributeError, TypeError):
            self.errors += 1
            return 0
        self.errors = 0
        new = [u for u in updates if u["update_id"] not in self.taken]
        for upd in new:
            n = upd["update_id"]
            self.taken.add(n)
            self.last = n
            try:
                msg = parse_update(upd)
                answer = self.handle(msg) if msg is not None else None
                if isinstance(answer, Future):
                    self.open[n] = answer               # the next person's message doesn't wait for this one
            except Exception as exc:  # one message that breaks our code must not stop the ones after it
                self._fault(exc)
        self._settle()
        return len(new)

    def _settle(self) -> None:
        """Acknowledge everything up to the first message still being answered, even what our code failed at."""
        for n in [n for n, f in self.open.items() if f.done()]:
            answer = self.open.pop(n)
            exc = None if answer.cancelled() else answer.exception()
            if exc is not None:
                self._fault(exc)
        if self.last >= 0:
            self.offset = min(self.open, default=self.last + 1)
            self.taken = {n for n in self.taken if n >= self.offset}

    def _fault(self, exc: BaseException) -> None:
        self.handler_errors.append(f"telegram message: {type(exc).__name__}: {exc}"[:300])
