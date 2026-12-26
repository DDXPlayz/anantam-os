"""Email for outreach: send one-to-one from the outreach mailbox (SMTP) and read replies (IMAP).

Gmail with an app password (Setup Guide): OUTREACH_EMAIL, OUTREACH_APP_PASSWORD; optional
OUTREACH_FROM_NAME. Every outreach email carries a plain opt-out line. Nothing bulk, no tracking pixels.
"""
from __future__ import annotations

import contextlib
import email
import email.policy
import imaplib
import os
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from html import unescape

OPT_OUT_LINE = "If this isn't relevant, just reply \"no thanks\" and we won't write again."


class EmailError(Exception):
    """It did not go out."""


class EmailUnsure(EmailError):
    """The connection broke while the server was taking it: it may have gone out, so it must not be sent again."""


# The server said no to this email: it has not left.
REFUSED = (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPHeloError,
           smtplib.SMTPNotSupportedError)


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
        self.smtp_factory = smtp_factory or self._connect

    def _connect(self):
        if self.port == 587:                            # the other common setting: plain first, then encrypted
            s = smtplib.SMTP(self.host, self.port, timeout=30)
            s.starttls(context=ssl.create_default_context())
            return s
        return smtplib.SMTP_SSL(self.host, self.port, context=ssl.create_default_context(), timeout=30)

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)

    def choose(self, prefer: str | None = None, department: str | None = None) -> str | None:
        return self.user

    def send(self, out: OutboundEmail, prefer: str | None = None, department: str | None = None) -> str:
        if not self.configured:
            raise EmailError("outreach mailbox not configured")
        try:
            msg = build_message(out, self.user, self.from_name)
        except ValueError as exc:                       # e.g. a line break in the subject
            raise EmailError(f"unusable email: {exc}"[:200]) from exc
        handed_over = taken = False
        try:
            with self.smtp_factory() as s:
                s.login(self.user, self.password)
                handed_over = True
                s.send_message(msg)
                taken = True
        except REFUSED as exc:
            raise EmailError(f"smtp: {type(exc).__name__}") from exc     # never echo the password
        except (smtplib.SMTPException, OSError) as exc:
            if not taken:                               # a fault while saying goodbye changes nothing
                kind = EmailUnsure if handed_over else EmailError
                raise kind(f"smtp: {type(exc).__name__}") from exc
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

    @staticmethod
    def _today():
        from datetime import datetime, timedelta, timezone
        return datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

    def _pick(self, prefer: str | None, department: str | None) -> SmtpSender:
        """A department sends from its own mailboxes first, then shared ones; never from another
        department's mailbox, so every reply lands with the department that wrote."""
        today = self._today()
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
        return chosen

    def choose(self, prefer: str | None = None, department: str | None = None) -> str | None:
        """The address the next email goes from, so it can be written down before it leaves."""
        return self._pick(prefer, department).user

    def send(self, out: OutboundEmail, prefer: str | None = None, department: str | None = None) -> str:
        today, chosen = self._today(), self._pick(prefer, department)
        try:
            mid = chosen.send(out)
        except EmailUnsure:
            self._count(chosen, today)                  # it may have gone out: counted, to stay under the limit
            raise
        self._count(chosen, today)
        return mid

    def _count(self, chosen: SmtpSender, today) -> None:
        day, n = self.sent_today.get(chosen.user, ("", 0))
        self.sent_today[chosen.user] = (today.isoformat(), (n if day == today.isoformat() else 0) + 1)
        self.first_send.setdefault(chosen.user, today.isoformat())
        self.last_used = chosen.user

    def fetch_unseen(self, limit: int = 50) -> list[InboundEmail]:
        """Every mailbox's new mail. One mailbox that fails never loses what the others already handed over (it is
        marked read by then); it fails the call only when nothing at all was read."""
        out: list[InboundEmail] = []
        self.read_errors, failed = [], None
        for r in self.readers:
            try:
                out += r.fetch_unseen(limit)
            except EmailError as exc:
                failed = exc
                self.read_errors.append(f"{r.user}: {exc}")
        if failed is not None and not out:
            raise failed
        return out


# Where the earlier email starts in a reply. Our own emails end with 'just reply "no thanks"', so a quoted copy left in
# would read as the person opting out.
QUOTE_START = re.compile(
    r"^\s*(?:>|-{2,}\s*(?:original message|forwarded message|reply above this line)|_{10,}\s*$|"
    r"on\b.{4,200}\bwrote:\s*$|(?:sent|date):\s.{6,}$)", re.I)
FROM_LINE = re.compile(r"^\s*\*?from:\*?\s.+", re.I)


def _text_of_html(html: str) -> str:
    """Readable text from an HTML email: many company mail systems send no plain version."""
    html = re.sub(r"(?is)<(script|style|head|title)\b.*?</\1\s*>|<!--.*?-->", " ", html)
    html = re.split(r"(?is)<blockquote\b|<div[^>]+(?:gmail_quote|divRplyFwdMsg|appendonsend)", html, maxsplit=1)[0]
    html = re.sub(r"\s+", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</(?:p|div|tr|li|h[1-6])\s*>", "\n", html)
    text = unescape(re.sub(r"<[^>]*>", "", html)).replace("\xa0", " ")
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", "\n".join(ln.strip() for ln in text.split("\n")))


def _new_part(text: str) -> str:
    """What the person wrote now, without the history below it."""
    lines, keep = text.splitlines(), []
    for i, line in enumerate(lines):
        pair = f"{line.rstrip()} {lines[i + 1].strip()}" if i + 1 < len(lines) else line     # "On ... \n wrote:"
        history = FROM_LINE.match(line) and any(re.match(r"\s*\*?(sent|date|to|subject):", ln, re.I)
                                                for ln in lines[i + 1:i + 4])
        if history or (QUOTE_START.match(line) and (keep or line.lstrip().startswith((">", "-", "_")))) or (
                line.lower().startswith("on ") and QUOTE_START.match(pair)):
            break
        keep.append(line)
    return "\n".join(keep).replace(OPT_OUT_LINE, "").strip()


def _plain_body(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html")) if msg.is_multipart() else msg
    try:
        text = str(part.get_content()) if part is not None else ""
        if part is not None and part.get_content_type() == "text/html":
            text = _text_of_html(text)
    except (LookupError, AttributeError, ValueError):
        return ""
    return _new_part(text)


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


def _read(raw: bytes, uid: str) -> InboundEmail:
    """parse_email, but a malformed email is still passed on, so a person looks at it."""
    try:
        return parse_email(raw, uid)
    except Exception as exc:  # broken headers and encodings are common in real mail
        return InboundEmail(sender="unreadable@mail.invalid", sender_name="Unreadable email",
                            subject=f"An email I couldn't read ({type(exc).__name__}): open it in the mailbox",
                            body="", message_id="", uid=uid)


class ImapReader:
    def __init__(self, user: str | None = None, password: str | None = None, *, host: str = "imap.gmail.com",
                 imap_factory=None) -> None:
        self.user = user if user is not None else os.environ.get("OUTREACH_EMAIL")
        self.password = password if password is not None else os.environ.get("OUTREACH_APP_PASSWORD")
        self.imap_factory = imap_factory or (lambda: imaplib.IMAP4_SSL(host, timeout=30))   # never hang for ever

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)

    def fetch_unseen(self, limit: int = 50) -> list[InboundEmail]:
        """Reads unseen mail in the inbox and marks it seen (it stays in Gmail)."""
        if not self.configured:
            return []
        out = []
        m = None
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
                    out.append(_read(raw, uid.decode()))
        except (imaplib.IMAP4.error, OSError) as exc:
            if not out:                                     # what was read is marked read: hand it over
                raise EmailError(f"imap: {type(exc).__name__}") from exc
        finally:
            if m is not None:
                with contextlib.suppress(imaplib.IMAP4.error, OSError):
                    m.logout()
        return out
