"""Channel-neutral message types and a simple outbox."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class InboundMessage:
    channel: str                 # "telegram" | "whatsapp"
    sender: str                  # channel-specific id (Telegram user id, WhatsApp phone number)
    text: str = ""
    media_ids: list[str] = field(default_factory=list)   # provider media ids to download later
    media_kinds: list[str] = field(default_factory=list) # image, video, audio, voice, document
    file_names: list[str] = field(default_factory=list)  # for documents, aligned with media_ids ("" otherwise)
    button_reply: str | None = None
    message_id: str = ""
    received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    heard: str | None = None           # set when a voice note was transcribed into `text`
    edited: bool = False               # a change to a message sent before, not a new one
    group: bool = False                # sent in a group chat: the PA answers only when called by name

    @property
    def has_media(self) -> bool:
        return bool(self.media_ids)


@dataclass
class OutboundMessage:
    channel: str
    to: str
    text: str
    buttons: list = field(default_factory=list)      # app.channels.senders.Button
    media: list = field(default_factory=list)        # local image paths shown before the text (albums)
    by: int = field(default=0, compare=False, repr=False)      # the turn it was written in (its thread)


class Outbox:
    """Records replies. The real senders (Telegram, WhatsApp) consume it once accounts exist."""

    def __init__(self) -> None:
        self.messages: list[OutboundMessage] = []
        self.talking: dict[tuple[str, str], int] = {}    # chats whose answer is being worked out, and by which turn

    def held(self, m: OutboundMessage) -> bool:
        """Its chat is in the middle of an answer elsewhere: it goes out with that answer, in the right order."""
        turn = self.talking.get((m.channel, m.to))
        return turn is not None and turn != threading.get_ident()

    def send(self, channel: str, to: str, text: str, buttons: list | None = None,
             media: list | None = None) -> OutboundMessage:
        m = OutboundMessage(channel, to, text, list(buttons or []), list(media or []),
                            by=threading.get_ident())
        self.messages.append(m)
        return m
