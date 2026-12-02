"""Calendar invites as .ics files (RFC 5545): free, and they work with any phone or calendar.

A meeting a lead agreed to comes to the person as an .ics file. Tapping it adds the event to their calendar,
with a reminder 30 minutes before. No calendar account or API is needed. The same file can be attached to
the person's email to the lead.
"""
from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone


def _esc(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n"))


def _fold(line: str) -> str:
    """Lines longer than 75 octets are folded (RFC 5545, 3.1)."""
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode("utf-8")) > 75:
            out.append(cur)
            cur = " " + ch
        else:
            cur += ch
    out.append(cur)
    return "\r\n".join(out)


def ics(title: str, start: datetime, minutes: int = 45, description: str = "", location: str = "",
        uid: str | None = None) -> str:
    utc = start.astimezone(timezone.utc)
    fmt = "%Y%m%dT%H%M%SZ"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Anantam//A.R.T.H.U.R.//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", "BEGIN:VEVENT",
             f"UID:{uid or secrets.token_hex(8)}@anantam",
             f"DTSTAMP:{datetime.now(timezone.utc).strftime(fmt)}",
             f"DTSTART:{utc.strftime(fmt)}",
             f"DTEND:{(utc + timedelta(minutes=minutes)).strftime(fmt)}",
             f"SUMMARY:{_esc(title)}"]
    if description:
        lines.append(f"DESCRIPTION:{_esc(description)}")
    if location:
        lines.append(f"LOCATION:{_esc(location)}")
    lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(title)}", "TRIGGER:-PT30M", "END:VALARM",
              "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold(ln) for ln in lines) + "\r\n"


def write_invite(folder: str, name: str, content: str) -> str:
    os.makedirs(folder, exist_ok=True)
    safe = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")[:40] or "meeting"
    path = os.path.join(folder, f"{safe}-{secrets.token_hex(3)}.ics")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(content)
    return path
