"""WhatsApp Cloud API webhook verification and parsing.

- GET verification: Meta calls with hub.mode=subscribe, hub.verify_token and hub.challenge.
- POST deliveries carry X-Hub-Signature-256 = "sha256=" + HMAC-SHA256(app_secret, raw body).
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any

from app.channels.model import InboundMessage

SIGNATURE_HEADER = "x-hub-signature-256"


def verify_subscription(mode: str | None, token: str | None, expected_token: str | None) -> bool:
    return bool(expected_token) and mode == "subscribe" and token is not None \
        and hmac.compare_digest(token, expected_token)


def verify_signature(raw_body: bytes, header_value: str | None, app_secret: str | None) -> bool:
    if not app_secret or not header_value or not header_value.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header_value.removeprefix("sha256="), expected)


def parse_payload(payload: dict[str, Any]) -> list[InboundMessage]:
    out: list[InboundMessage] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for m in value.get("messages", []):
                kind = m.get("type")
                msg = InboundMessage(channel="whatsapp", sender=m.get("from", ""),
                                     message_id=m.get("id", ""))
                if kind == "text":
                    msg.text = m["text"].get("body", "")
                elif kind in ("image", "video", "audio", "document", "sticker"):
                    media = m[kind]
                    msg.media_ids.append(media.get("id", ""))
                    msg.media_kinds.append("voice" if kind == "audio" and media.get("voice") else kind)
                    msg.file_names.append(str(media.get("filename", "")))
                    msg.text = media.get("caption", "")
                elif kind == "interactive":
                    inter = m["interactive"]
                    reply = inter.get("button_reply") or inter.get("list_reply") or {}
                    msg.button_reply = reply.get("id")
                elif kind == "button":
                    msg.button_reply = m["button"].get("payload")
                out.append(msg)
    return out
