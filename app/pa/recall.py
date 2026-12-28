"""What Arthur remembers, and where each thing came from (ADR-0019).

Everything here is a record with a kind, a source and a date: facts, decisions, preferences, partners, leads,
opportunities and finished work. A chat log is not a memory, so nothing is quoted from one.

  remember: posts never use exclamation marks     -> a standing preference every department sees
  what do you remember                            -> the preferences, numbered
  forget 2                                        -> takes one back (the ledger keeps the history)
  what do you know about <name>                   -> every record that mentions it, with its source and date
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.core.facts import Fact, Sensitivity, Status

IST = timezone(timedelta(hours=5, minutes=30))
SUBJECT = "org:preferences"
SHOWN = (Sensitivity.PUBLIC, Sensitivity.INTERNAL)
# Words that say nothing about the subject of a question.
STOP = set(re.findall(r"\w+", """
    a an and are about any as at be but by did do does for from had has have how i in is it its me my of on
    or our should that the their them they this to us was we were what when where which who why will with you
    your know tell last week month remember decided decide decision all got"""))
ALIKE = 0.45  # probably a new version of an old one: ask


@dataclass
class Found:
    kind: str
    text: str
    source: str
    at: datetime | None
    score: float

    def line(self) -> str:
        when = f", {self.at.astimezone(IST):%d %b %Y}" if self.at else ""
        return f"- {self.kind}: {self.text} ({self.source}{when})"


def words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9\u0900-\u097f]{2,}", text.lower()):
        if w not in STOP:
            w = w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
            out.add(re.sub(r"(?<=[a-z]{4})(?:ing|ed)$", "", w))       # "posting" finds "post daily"
    return out


def alike(a: str, b: str) -> float:
    x, y = words(a), words(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def where_from(source: str) -> str:
    """A source in words, without ids nobody can use."""
    kind = source.split(":", 1)[0]
    return {
        "approval": "approved strategy",
        "lead": "outreach",
        "partner": "partner register",
        "lane": "Claude",
        "submission": "your report",
        "confirmation": "your confirmation",
        "telegram": "said on Telegram",
        "whatsapp": "said on WhatsApp",
        "dashboard": "said on the dashboard",
        "chat": "said in chat",
        "notes": "meeting notes",
        "learned": "learned from your decisions",
    }.get(kind, source if source.startswith("http") else kind.replace("_", " "))


def preferences(org) -> list[Fact]:
    return [
        f
        for f in org.facts.history(SUBJECT, "preference")
        if org.facts.is_current(f.id) and f.status is Status.VERIFIED
    ]


def learned_rules(org) -> list[Fact]:
    """Standing rules learned from the founder's decisions and approved by them (app/wiring_learning.py)."""
    return [f for f in org.facts.history("org:rules", "standing_rule")
            if org.facts.is_current(f.id) and f.status is Status.VERIFIED and isinstance(f.value, dict)]


def said(f: Fact) -> str:
    return str(f.value.get("text", "")) if isinstance(f.value, dict) else str(f.value)


def preference_lines(org, limit: int = 20) -> list[str]:
    return [f"- {f.value}" for f in preferences(org)[-limit:]]


def remember(org, person: str, text: str, *, replacing: str = "") -> Fact:
    f = Fact(
        subject=SUBJECT,
        kind="preference",
        value=text,
        source=f"chat:{person}",
        writer=person,
        supersedes=replacing or None,
    )
    return org.facts.verify(org.facts.add(f).id, by=person, human=True)


def decisions(org, about: str = "", days: int | None = None) -> list[Fact]:
    since = datetime.now(timezone.utc) - timedelta(days=days) if days else None
    want = words(about)
    return [
        f
        for f in org.facts.all()
        if f.kind == "decision"
        and f.status is Status.VERIFIED
        and org.facts.is_current(f.id)
        and f.sensitivity in SHOWN
        and (since is None or f.recorded_at >= since)
        and (not want or want & words(str(f.value)))
    ]


def search(org, person: str, about: str, limit: int = 10) -> list[Found]:
    """Records that mention it, best match first, and only what this person may see."""
    want = words(about)
    if not want:
        return []
    can = org.access.can
    rows: list[tuple[str, str, str, datetime | None]] = []
    for f in org.facts.all():
        if (
            not org.facts.is_current(f.id)
            or f.sensitivity not in SHOWN
            or f.status in (Status.RETRACTED, Status.SUPERSEDED)
        ):
            continue
        if f.kind in ("media_hashes", "consent") or (
            f.kind in ("critique", "strategy") and not can(person, "decisions.founder")
        ):
            continue
        if f.kind == "standing_rule" and isinstance(f.value, dict):       # learned from the founder (ADR-0031)
            rows.append(("learned rule", str(f.value.get("text", "")), "your decisions", f.recorded_at))
            continue
        sure = "" if f.status is Status.VERIFIED else " (not confirmed)"
        name = f.subject.split(":", 1)[-1] if f.subject.startswith("org:") else ""
        text = f"{name + ': ' if name and name not in ('anantam', 'preferences') and name not in str(f.value) else ''}"
        rows.append(
            (
                f.kind.removeprefix("past_").replace("_", " ") + sure,
                text + str(f.value)[:260],
                where_from(f.source),
                f.recorded_at,
            )
        )
    if can(person, "partners.view") and getattr(org, "partnerships", None) is not None:
        for p in org.partnerships.partners.values():
            last = p.notes[-1][1] if p.notes else ""
            rows.append(
                (
                    "partner",
                    f"{p.org} ({p.kind}, {p.status}){': ' + p.agreed if p.agreed else ''}"
                    + (f"; last note: {last}" if last else ""),
                    "partner register",
                    datetime.fromisoformat(p.last_contact + "T12:00:00+05:30") if p.last_contact else None,
                )
            )
    if can(person, "leads.view") and org.outreach is not None:
        for ld in org.outreach.leads.values():
            rows.append(
                (
                    "lead",
                    f"{ld.org} ({ld.kind}, {ld.stage.value.replace('_', ' ')}): {ld.why_fit[:160]}",
                    ld.source if ld.source.startswith("http") else "outreach",
                    None,
                )
            )
    if can(person, "opportunities.view") and org.opportunities is not None:
        for o in org.opportunities.items.values():
            due = f", closes {o.deadline:%d %b %Y}" if o.deadline else ""
            rows.append(("opportunity", f"{o.name} ({o.status.value}{due}): {o.why[:140]}", o.url, None))
    board = getattr(org, "work", None)
    if board is not None:
        for w in board.items.values():
            if w.status.value == "done" and org.may_ask(person, w.action):
                rows.append(
                    (
                        f"{w.department} work {w.id}",
                        f"{w.title}: {w.result.get('summary', '')}"[:260],
                        "work board",
                        w.updated_at,
                    )
                )
    out = []
    for kind, text, source, at in rows:
        hit = want & words(f"{kind} {text}")
        if hit:
            out.append(Found(kind, " ".join(text.split()), source, at, len(hit) / len(want)))
    top = max((f.score for f in out), default=0.0)
    out = [f for f in out if f.score >= max(top * 0.6, 0.34)]
    epoch = datetime(2000, 1, 1, tzinfo=timezone.utc)
    return sorted(out, key=lambda f: (f.score, f.at or epoch), reverse=True)[:limit]


def attach_recall(org) -> None:
    pending: dict[str, tuple[str, str]] = {}  # person -> (new text, id of the one it may replace)

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip(" .!?")
        if person in pending and org.dispatcher.expecting(person, "preference"):
            if low in ("replace", "yes", "y", "haan", "ok", "update"):
                new, old = pending.pop(person)
                if org.facts.is_current(old):
                    remember(org, person, new, replacing=old)
                else:
                    remember(org, person, new)
                return f"Updated: {new}"
            if low in ("keep both", "both", "no", "n", "nahi"):
                new, _ = pending.pop(person)
                org.undo.did(person, "fact", f"remembered: {new}", id=remember(org, person, new).id)
                return f"I'll remember both. New: {new}"
        m = re.match(r"^\s*(?:please\s+)?remember(?:\s+that|\s*:|\s+(?!when\b|to\b|about\b|if\b|how\b|the time\b|"
        r"last\b))\s*"
                     r"(?P<what>.{4,400})(?<!\?)$", text, re.I | re.S)
        if m:
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can set what every department follows."
            what = " ".join(m.group("what").split()).rstrip(".")
            # A rule learned from their decisions (ADR-0031) counts too: their own words can replace it.
            near = max(preferences(org) + learned_rules(org), key=lambda f: alike(said(f), what), default=None)
            score = alike(said(near), what) if near is not None else 0.0
            if near is not None and said(near).lower() == what.lower():
                return "I already have that one."
            if score >= ALIKE:
                pending[person] = (what, near.id)
                org.dispatcher.expect(person, "preference")
                known = "learned this rule from your decisions" if near.kind == "standing_rule" else "already remember"
                return f'I {known}: "{said(near)}". Say "replace" to change it to "{what}", or "keep both".'
            org.undo.did(person, "fact", f"remembered: {what}", id=remember(org, person, what).id)
            return f"I'll remember that, and every department will follow it: {what}"
        if low in ("what do you remember", "preferences", "what have i asked you to remember"):
            got = preferences(org)
            if not got:
                return "Nothing yet. Say 'remember: ...' and every department follows it."
            return (
                "\n".join(
                    f"{i}. {f.value} (since {f.recorded_at.astimezone(IST):%d %b %Y})" for i, f in enumerate(got, 1)
                )
                + "\n\n'forget 1' takes one back."
            )
        m = re.fullmatch(r"forget (?:number |no\.? )?(\d{1,3})", low)
        if m:
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can change what every department follows."
            got, n = preferences(org), int(m.group(1))
            if not 1 <= n <= len(got):
                return "I don't have that number. Say 'what do you remember' for the list."
            org.facts.retract(got[n - 1].id, by=person)
            org.undo.did(person, "forgotten", f"forgotten: {got[n - 1].value}", value=str(got[n - 1].value))
            return f"Forgotten: {got[n - 1].value}"
        return None

    org.dispatcher.handlers.append(handler)
