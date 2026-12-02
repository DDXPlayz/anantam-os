"""Telegram long polling: the PA works with only a bot token (no domain, no HTTPS, no server).

Used when TELEGRAM_MODE=polling (for running on the founder's PC, or before the domain exists).
On the Oracle server the webhook is used instead.
"""
from __future__ import annotations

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


class TelegramPoller:
    def __init__(self, token: str, handle, *, client: httpx.Client | None = None) -> None:
        self.token = token
        self.handle = handle                    # callable(InboundMessage) -> None
        self.http = client or httpx.Client(timeout=40)
        self.offset: int | None = None
        self.errors = 0

    def start(self) -> None:
        """Polling and webhooks are exclusive in Telegram: remove any webhook first; register the menu."""
        self.http.post(f"https://api.telegram.org/bot{self.token}/deleteWebhook", json={})
        set_commands(self.token, self.http)

    def poll_once(self, wait_seconds: int = 25) -> int:
        body: dict = {"timeout": wait_seconds, "allowed_updates": ["message", "edited_message", "callback_query"]}
        if self.offset is not None:
            body["offset"] = self.offset
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/getUpdates", json=body)
        except httpx.HTTPError:
            self.errors += 1
            return 0
        if r.status_code != 200:
            self.errors += 1
            return 0
        updates = r.json().get("result", [])
        for upd in updates:
            self.offset = upd["update_id"] + 1          # acknowledge, even if handling fails
            msg = parse_update(upd)
            if msg is not None:
                self.handle(msg)
        return len(updates)
