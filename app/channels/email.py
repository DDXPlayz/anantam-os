"""Email for outreach: send one-to-one from the outreach mailbox (SMTP) and read replies (IMAP).

Gmail with an app password (Setup Guide): OUTREACH_EMAIL, OUTREACH_APP_PASSWORD; optional
OUTREACH_FROM_NAME. Every outreach email carries a plain opt-out line. Nothing bulk, no tracking pixels.
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import os
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

OPT_OUT_LINE = "If this isn't relevant, just reply \"no thanks\" and we won't write again."


class EmailError(Exception):
    pass


@dataclass
class InboundEmail:
    sender: str                 # bare address, lower-case
    sender_name: str
    subject: str
    body: str                   # plain text, quoted history trimmed
    message_id: str
    in_reply_to: str = ""
    auto: bool = False          # auto-reply / out-of-office / bounce headers
    bounce: bool = False
    uid: str = ""


@dataclass
class OutboundEmail:
    to: str
    subject: str
    body: str
    in_reply_to: str | None = None
    message_id: str = field(default_factory=lambda: make_msgid(domain="anantam.outreach"))


def build_message(out: OutboundEmail, from_addr: str, from_name: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((from_name, from_addr))
    msg["To"] = out.to
    msg["Subject"] = out.subject
    msg["Message-ID"] = out.message_id
    if out.in_reply_to:
        msg["In-Reply-To"] = out.in_reply_to
        msg["References"] = out.in_reply_to
    body = out.body.rstrip()
    if OPT_OUT_LINE not in body:
        body += "\n\n" + OPT_OUT_LINE
    msg.set_content(body)
    return msg


class SmtpSender:
    def __init__(self, user: str | None = None, password: str | None = None, *, host: str = "smtp.gmail.com",
                 port: int = 465, from_name: str | None = None, smtp_factory=None) -> None:
        self.user = user if user is not None else os.environ.get("OUTREACH_EMAIL")
        self.password = password if password is not None else os.environ.get("OUTREACH_APP_PASSWORD")
        self.host, self.port = host, port
        self.from_name = from_name or os.environ.get("OUTREACH_FROM_NAME", "Anantam")
        self.smtp_factory = smtp_factory or (lambda: smtplib.SMTP_SSL(self.host, self.port,
                                                                     context=ssl.create_default_context(),
                                                                     timeout=30))

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)

    def send(self, out: OutboundEmail, prefer: str | None = None, department: str | None = None) -> str:
        if not self.configured:
            raise EmailError("outreach mailbox not configured")
        msg = build_message(out, self.user, self.from_name)
        try:
            with self.smtp_factory() as s:
                s.login(self.user, self.password)
                s.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailError(f"smtp: {type(exc).__name__}") from exc     # never echo the password
        self.last_used = self.user
        return out.message_id


class MailboxPool:
    """Several outreach mailboxes. Each warms up on its own ramp; sends go to whichever has room today;
    follow-ups come from the mailbox that sent the first email, so a thread stays in one inbox."""

    def __init__(self, senders: list[SmtpSender], readers: list[ImapReader], ramp) -> None:
        self.senders, self.readers, self.ramp = senders, readers, ramp    # ramp(first_send, today) -> per day
        self.first_send: dict[str, str] = {}                              # address -> ISO date of first send
        self.sent_today: dict[str, tuple[str, int]] = {}                  # address -> (ISO date, count)
        self.last_used: str | None = None
        self.owners: dict[str, str] = {}          # address -> department that owns it (others are shared)

    @property
    def configured(self) -> bool:
        return any(s.configured for s in self.senders)

    def department_capacity(self, department: str, today) -> int:
        """Today's safe sends for one department: its own mailboxes plus the shared ones."""
        return sum(max(0, self._room(s, today)) for s in self.senders
                   if s.configured and self.owners.get(s.user) in (department, None))

    def capacity(self, today) -> int:
        from datetime import date
        return sum(self.ramp(date.fromisoformat(self.first_send[s.user]) if s.user in self.first_send else None,
                             today) for s in self.senders if s.configured)

    def _room(self, s: SmtpSender, today) -> int:
        from datetime import date
        day, n = self.sent_today.get(s.user, ("", 0))
        used = n if day == today.isoformat() else 0
        first = date.fromisoformat(self.first_send[s.user]) if s.user in self.first_send else None
        return self.ramp(first, today) - used

    def send(self, out: OutboundEmail, prefer: str | None = None, department: str | None = None) -> str:
        """A department sends from its own mailboxes first, then shared ones; never from another
        department's mailbox, so every reply lands with the department that wrote."""
        from datetime import datetime, timedelta, timezone
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        live = [s for s in self.senders if s.configured]
        if prefer:
            chosen = next((s for s in live if s.user == prefer), None)
        else:
            open_ = [s for s in live if self._room(s, today) > 0]
            own = [s for s in open_ if department and self.owners.get(s.user) == department]
            shared = [s for s in open_ if s.user not in self.owners]
            chosen = max(own or shared, key=lambda s: self._room(s, today), default=None)
        if chosen is None:
            raise EmailError("no outreach mailbox has room today")
        mid = chosen.send(out)
        day, n = self.sent_today.get(chosen.user, ("", 0))
        self.sent_today[chosen.user] = (today.isoformat(), (n if day == today.isoformat() else 0) + 1)
        self.first_send.setdefault(chosen.user, today.isoformat())
        self.last_used = chosen.user
        return mid

    def fetch_unseen(self, limit: int = 50) -> list[InboundEmail]:
        out: list[InboundEmail] = []
        for r in self.readers:
            out += r.fetch_unseen(limit)
        return out


def _plain_body(msg) -> str:
    part = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    try:
        text = part.get_content() if part is not None else ""
    except (LookupError, AttributeError):
        text = ""
    keep = []
    for line in str(text).splitlines():
        if line.startswith(">") or (line.startswith("On ") and line.rstrip().endswith("wrote:")):
            break                                           # stop at the quoted history
        keep.append(line)
    return "\n".join(keep).strip()


def parse_email(raw: bytes, uid: str = "") -> InboundEmail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(str(msg.get("From", "")))
    auto = (str(msg.get("Auto-Submitted", "no")).lower() != "no"
            or msg.get("X-Autoreply") is not None
            or "out of office" in str(msg.get("Subject", "")).lower()
            or "automatic reply" in str(msg.get("Subject", "")).lower())
    bounce = ("mailer-daemon" in addr.lower() or "postmaster" in addr.lower()
              or "delivery status notification" in str(msg.get("Subject", "")).lower())
    return InboundEmail(sender=addr.lower(), sender_name=name, subject=str(msg.get("Subject", "")),
                        body=_plain_body(msg), message_id=str(msg.get("Message-ID", "")),
                        in_reply_to=str(msg.get("In-Reply-To", "")), auto=auto or bounce, bounce=bounce, uid=uid)


class ImapReader:
    def __init__(self, user: str | None = None, password: str | None = None, *, host: str = "imap.gmail.com",
                 imap_factory=None) -> None:
        self.user = user if user is not None else os.environ.get("OUTREACH_EMAIL")
        self.password = password if password is not None else os.environ.get("OUTREACH_APP_PASSWORD")
        self.imap_factory = imap_factory or (lambda: imaplib.IMAP4_SSL(host))

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)

    def fetch_unseen(self, limit: int = 50) -> list[InboundEmail]:
        """Reads unseen mail in the inbox and marks it seen (it stays in Gmail)."""
        if not self.configured:
            return []
        out = []
        try:
            m = self.imap_factory()
            m.login(self.user, self.password)
            m.select("INBOX")
            _, data = m.uid("search", None, "UNSEEN")
            uids = (data[0] or b"").split()[:limit]
            for uid in uids:
                _, parts = m.uid("fetch", uid, "(RFC822)")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if raw:
                    out.append(parse_email(raw, uid.decode()))
            m.logout()
        except (imaplib.IMAP4.error, OSError) as exc:
            raise EmailError(f"imap: {type(exc).__name__}") from exc
        return out
