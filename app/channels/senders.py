"""Real senders for team chat: Telegram Bot API and WhatsApp Cloud API.

These carry PA replies and approval cards to the team. Anything public (posts, emails,
pitches) does not go through here directly: it passes `gate.check` first.

Secrets from the environment: TELEGRAM_BOT_TOKEN; WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID.
WhatsApp note: free-form replies are only allowed within 24 hours of the person's last message.
Outside that window Meta requires an approved template; `send` then fails with a clear error and
the caller falls back to Telegram or waits for the person to write first.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

import httpx

MAX_BUTTONS = 3                 # WhatsApp reply buttons; Telegram allows more, we keep them equal
WA_BUTTON_TITLE_MAX = 20
WA_GRAPH_VERSION = os.environ.get("WHATSAPP_GRAPH_VERSION", "v23.0")   # re-check when the number exists


class SendError(Exception):
    pass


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
        body: dict = {"chat_id": chat_id, "text": text[:4096]}
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[{"text": b.title, "callback_data": b.id[:64]}
                                                         for b in buttons[:MAX_BUTTONS]]]}
        try:
            r = self.http.post(f"https://api.telegram.org/bot{self.token}/sendMessage", json=body)
        except httpx.HTTPError as exc:
            raise SendError(f"telegram: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise SendError(f"telegram: HTTP {r.status_code}")     # never echo the URL: it has the token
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
            raise SendError(f"whatsapp template: HTTP {r.status_code}")
        return r.json()

    def send(self, to: str, text: str, buttons: list[Button] | None = None) -> dict:
        if not self.token or not self.phone_number_id:
            raise SendError("WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID not set")
        if buttons:
            body = {"messaging_product": "whatsapp", "to": to, "type": "interactive",
                    "interactive": {"type": "button", "body": {"text": text[:1024]},
                                    "action": {"buttons": [
                                        {"type": "reply", "reply": {"id": b.id[:256],
                                                                    "title": b.title[:WA_BUTTON_TITLE_MAX]}}
                                        for b in buttons[:MAX_BUTTONS]]}}}
        else:
            body = {"messaging_product": "whatsapp", "to": to, "type": "text",
                    "text": {"body": text[:4096]}}
        try:
            r = self.http.post(f"https://graph.facebook.com/{WA_GRAPH_VERSION}/{self.phone_number_id}/messages",
                               json=body, headers={"Authorization": f"Bearer {self.token}"})
        except httpx.HTTPError as exc:
            raise SendError(f"whatsapp: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise SendError(f"whatsapp: HTTP {r.status_code}")
        return r.json()
