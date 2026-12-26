"""Telegram Bot API webhook parsing and verification.

Telegram sends the secret we register with setWebhook in the header
X-Telegram-Bot-Api-Secret-Token; anything without the right secret is rejected.
"""
from __future__ import annotations

import hmac
from typing import Any

from app.channels.model import InboundMessage

SECRET_HEADER = "x-telegram-bot-api-secret-token"


def verify_secret(header_value: str | None, expected: str | None) -> bool:
    if not expected or not header_value:
        return False
    return hmac.compare_digest(header_value, expected)


def parse_update(update: dict[str, Any]) -> InboundMessage | None:
    msg = update.get("message") or update.get("edited_message")
    if msg is None and "callback_query" in update:
        cq = update["callback_query"]
        return InboundMessage(channel="telegram", sender=str(cq["from"]["id"]),
                              button_reply=cq.get("data"), message_id=str(cq.get("id", "")))
    if msg is None:
        return None
    media_ids, kinds, names = [], [], []
    if "photo" in msg and msg["photo"]:
        media_ids.append(msg["photo"][-1]["file_id"])   # largest size
        kinds.append("image")
        names.append("")
    for kind in ("video", "voice", "audio", "document"):
        if kind in msg:
            media_ids.append(msg[kind]["file_id"])
            kinds.append(kind)
            names.append(str(msg[kind].get("file_name", "")))
    return InboundMessage(channel="telegram", sender=str(msg["from"]["id"]),
                          text=msg.get("text") or msg.get("caption") or "",
                          media_ids=media_ids, media_kinds=kinds, file_names=names,
                          message_id=str(msg.get("message_id", "")), edited="message" not in update,
                          group=(msg.get("chat") or {}).get("type") in ("group", "supergroup"))
