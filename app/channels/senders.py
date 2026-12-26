"""Real senders for team chat: Telegram Bot API and WhatsApp Cloud API.

These carry PA replies and approval cards to the team. Anything public (posts, emails,
pitches) does not go through here directly: it passes `gate.check` first.

Secrets from the environment: TELEGRAM_BOT_TOKEN; WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID.
WhatsApp note: free-form replies are only allowed within 24 hours of the person's last message.
Outside that window Meta requires an approved template; `send` then fails with a clear error and
the caller falls back to Telegram or waits for the person to write first.
"""
from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass

import httpx

MAX_BUTTONS = 3                 # WhatsApp reply buttons; Telegram allows more, we keep them equal
WA_BUTTON_TITLE_MAX = 20
WA_GRAPH_VERSION = os.environ.get("WHATSAPP_GRAPH_VERSION", "v23.0")   # re-check when the number exists


# Meta's WhatsApp Cloud API error codes where sending the same message again can never work (the number can't get
# WhatsApp messages, isn't allowed, or the message itself is malformed). Not here, on purpose: 131047 (outside the
# 24-hour window: reopens when they write), rate limits (130429, 131048, 131056), 131049 (held back by Meta for now),
# 190 (our token: fixed by renewing it) and Meta's own faults (1, 2, 131000). Docs: developers.facebook.com/docs/
# whatsapp/cloud-api/support/error-codes (checked 26 Dec 2026).
WA_PERMANENT = {
    100,        # invalid parameter
    131008,     # required parameter missing
    131009,     # parameter value not valid (e.g. a malformed phone number)
    131021,     # recipient is the sender's own number
    131026,     # message undeliverable: not on WhatsApp, or can't receive it
    131030,     # recipient not in the allowed list (test number)
    131050,     # the person stopped marketing messages from us
    131051,     # unsupported message type
    132000, 132001, 132005, 132007, 132012, 132015, 132016,    # template missing, paused, disabled or mismatched
}

MESSAGE_MAX = 4096              # one text message on Telegram and on WhatsApp
WA_CARD_MAX = 1024              # a WhatsApp message with buttons


class SendError(Exception):
    """`permanent`: trying the same message again can't work (the person blocked the bot, the chat is gone)."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


def split_text(text: str, limit: int = MESSAGE_MAX) -> list[str]:
    """The whole text in pieces that fit, cut between paragraphs, lines or words. Nothing is dropped: an approval
    card that ended halfway would be approved unread."""
    out, rest = [], text or ""
    while len(rest) > limit:
        cut = next((at for sep in ("\n\n", "\n", " ") if (at := rest.rfind(sep, limit // 2, limit)) > 0), limit)
        out.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return [p for p in out if p] + ([rest] if rest or not out else [])


@dataclass
class Button:
    id: str                     # e.g. "approve:42"; comes back as InboundMessage.button_reply
    title: str


class TelegramSender:
    def __init__(self, token: str | None = None, *, client: httpx.Client | None = None) -> None:
        self.token = token if token is not None else os.environ.get("TELEGRAM_BOT_TOKEN")
        self.http = client or httpx.Client(timeout=20)

    def send(self, chat_id: str, text: str, buttons: list[Button] | None = None) -> dict:
        if not self.token:
            raise SendError("TELEGRAM_BOT_TOKEN not set")
        *before, text = split_text(text)
        for part in before:                             # the buttons go under the last part
            self._message({"chat_id": chat_id, "text": part})
        body: dict = {"chat_id": chat_id, "text": text}
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[{"text": b.title, "callback_data": b.id[:64]}
                                                         for b in buttons[:MAX_BUTTONS]]]}
        return self._message(body)

    def ack_button(self, callback_id: str) -> None:
        """Tell Telegram the tap arrived; without it the button keeps spinning. Best effort."""
        if self.token and callback_id:
            with contextlib.suppress(httpx.HTTPError):
                self.http.post(f"https://api.telegram.org/bot{self.token}/answerCallbackQuery",
                               json={"callback_query_id": callback_id})

    def _message(self, body: dict) -> dict:
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/sendMessage", json=body)
        except httpx.HTTPError as exc:
            raise SendError(f"telegram: {type(exc).__name__}") from exc
        if r.status_code != 200:
            # Never echo the URL: it has the token. 400/403: the chat doesn't exist or the person blocked the bot.
            raise SendError(f"telegram: HTTP {r.status_code}", permanent=r.status_code in (400, 403))
        return r.json()

    def download(self, file_id: str) -> bytes:
        """Fetch a file the team sent (photos, voice notes). Telegram allows up to 20 MB per file."""
        if not self.token:
            raise SendError("TELEGRAM_BOT_TOKEN not set")
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/getFile", json={"file_id": file_id})
            if r.status_code != 200:
                raise SendError(f"telegram getFile: HTTP {r.status_code}")
            path = r.json()["result"]["file_path"]
            f = self.http.get(f"https://api.telegram.org/file/bot{self.token}/{path}")
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise SendError(f"telegram download: {type(exc).__name__}") from exc
        if f.status_code != 200:
            raise SendError(f"telegram download: HTTP {f.status_code}")
        return f.content

    def send_video(self, chat_id: str, path: str, caption: str = "") -> dict:
        if not self.token:
            raise SendError("TELEGRAM_BOT_TOKEN not set")
        with open(path, "rb") as fh:
            files = {"video": ("reel.mp4", fh.read(), "video/mp4")}
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/sendVideo",
                               data={"chat_id": chat_id, "caption": caption[:1024], "supports_streaming": "true"},
                               files=files)
        except httpx.HTTPError as exc:
            raise SendError(f"telegram: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise SendError(f"telegram video: HTTP {r.status_code}")
        return r.json()

    def send_document(self, chat_id: str, path: str, caption: str = "") -> dict:
        """A file such as a calendar invite (.ics): tapping it adds the event to the phone's calendar."""
        if not self.token:
            raise SendError("TELEGRAM_BOT_TOKEN not set")
        with open(path, "rb") as fh:
            files = {"document": (os.path.basename(path), fh.read(), "application/octet-stream")}
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/sendDocument",
                               data={"chat_id": chat_id, "caption": caption[:1024]}, files=files)
        except httpx.HTTPError as exc:
            raise SendError(f"telegram: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise SendError(f"telegram document: HTTP {r.status_code}")
        return r.json()

    def send_album(self, chat_id: str, paths: list[str], caption: str = "") -> dict:
        """Up to 10 photos as one album, so the approver sees exactly what will be posted."""
        if not self.token:
            raise SendError("TELEGRAM_BOT_TOKEN not set")
        paths = paths[:10]
        if not paths:
            return {}
        media, files = [], {}
        for i, p in enumerate(paths):
            item = {"type": "photo", "media": f"attach://p{i}"}
            if i == 0 and caption:
                item["caption"] = caption[:1024]
            media.append(item)
            with open(p, "rb") as fh:
                files[f"p{i}"] = (f"p{i}.jpg", fh.read(), "image/jpeg")
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/sendMediaGroup",
                               data={"chat_id": chat_id, "media": json.dumps(media)}, files=files)
        except httpx.HTTPError as exc:
            raise SendError(f"telegram: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise SendError(f"telegram album: HTTP {r.status_code}")
        return r.json()


def whatsapp_error(r: httpx.Response, what: str) -> SendError:
    """A refused WhatsApp call, with Meta's error code (never the token), marked permanent when retrying can't help."""
    code = None
    with contextlib.suppress(ValueError, AttributeError, TypeError):
        code = int((r.json().get("error") or {}).get("code"))
    detail = f"HTTP {r.status_code}" + (f", error {code}" if code is not None else "")
    return SendError(f"{what}: {detail}", permanent=code in WA_PERMANENT)


class WhatsAppSender:
    def __init__(self, token: str | None = None, phone_number_id: str | None = None, *,
                 client: httpx.Client | None = None) -> None:
        self.token = token if token is not None else os.environ.get("WHATSAPP_TOKEN")
        self.phone_number_id = (phone_number_id if phone_number_id is not None
                                else os.environ.get("WHATSAPP_PHONE_NUMBER_ID"))
        self.http = client or httpx.Client(timeout=20)

    def download(self, media_id: str) -> bytes:
        """WhatsApp media: look up the short-lived URL, then fetch it with the same token."""
        if not self.token:
            raise SendError("WHATSAPP_TOKEN not set")
        auth = {"Authorization": f"Bearer {self.token}"}
        try:
            r = self.http.get(f"https://graph.facebook.com/{WA_GRAPH_VERSION}/{media_id}", headers=auth)
            if r.status_code != 200:
                raise SendError(f"whatsapp media: HTTP {r.status_code}")
            f = self.http.get(r.json()["url"], headers=auth)
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise SendError(f"whatsapp media: {type(exc).__name__}") from exc
        if f.status_code != 200:
            raise SendError(f"whatsapp media: HTTP {f.status_code}")
        return f.content

    def send_template(self, to: str, name: str, language: str = "en") -> dict:
        """An approved template message: the only kind allowed outside the 24-hour window."""
        if not self.token or not self.phone_number_id:
            raise SendError("WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID not set")
        body = {"messaging_product": "whatsapp", "to": to, "type": "template",
                "template": {"name": name, "language": {"code": language}}}
        try:
            r = self.http.post(f"https://graph.facebook.com/{WA_GRAPH_VERSION}/{self.phone_number_id}/messages",
                               json=body, headers={"Authorization": f"Bearer {self.token}"})
        except httpx.HTTPError as exc:
            raise SendError(f"whatsapp: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise whatsapp_error(r, "whatsapp template")
        return r.json()

    def send(self, to: str, text: str, buttons: list[Button] | None = None) -> dict:
        if not self.token or not self.phone_number_id:
            raise SendError("WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID not set")
        if buttons and len(text) > WA_CARD_MAX:         # the full text first, then a short card with the buttons
            self.send(to, text)
            text = split_text(text, 200)[0] + "\n\n(The full text is in the message above.)"
        elif not buttons:
            *before, text = split_text(text)
            for part in before:
                self.send(to, part)
        if buttons:
            body = {"messaging_product": "whatsapp", "to": to, "type": "interactive",
                    "interactive": {"type": "button", "body": {"text": text},
                                    "action": {"buttons": [
                                        {"type": "reply", "reply": {"id": b.id[:256],
                                                                    "title": b.title[:WA_BUTTON_TITLE_MAX]}}
                                        for b in buttons[:MAX_BUTTONS]]}}}
        else:
            body = {"messaging_product": "whatsapp", "to": to, "type": "text",
                    "text": {"body": text}}
        try:
            r = self.http.post(f"https://graph.facebook.com/{WA_GRAPH_VERSION}/{self.phone_number_id}/messages",
                               json=body, headers={"Authorization": f"Bearer {self.token}"})
        except httpx.HTTPError as exc:
            raise SendError(f"whatsapp: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise whatsapp_error(r, "whatsapp")
        return r.json()
