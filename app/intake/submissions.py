"""Activity submission intake (Blueprint V2.2, section 19; Workflow 1).

Store first, then link to an activity, then extract claims as `asserted` facts, then ask the founder
one confirmation message. Numbers like "about 30 kids" stay asserted and approximate until confirmed.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from app.core.events import Event, EventLog
from app.core.facts import ClaimLevel, Fact, FactStore, Sensitivity
from app.pa.reminders import Activity, ActivityStatus

IST = timezone(timedelta(hours=5, minutes=30))
COUNT_PATTERN = re.compile(
    r"(?:(about|around|approx(?:imately)?|lagbhag|~)\s*)?(\d{1,4})\s*"
    r"(kids|students|children|participants|bachche|bacche|bachhe|log)", re.I)


@dataclass
class Submission:
    sender: str
    text: str
    media: list[bytes] = field(default_factory=list)
    media_refs: list[str] = field(default_factory=list)   # channel media ids not downloaded yet
    received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def media_hashes(self) -> list[str]:
        return [hashlib.sha256(m).hexdigest() for m in self.media]


@dataclass
class IntakeResult:
    activity: Activity
    facts: list[Fact]
    confirmation_prompt: str
    gaps: list[str]


def _link_activity(activities: list[Activity], when: date, text: str,
                   prefer: Activity | None = None, done=lambda a: False) -> Activity:
    """Which session a report belongs to. A session whose report is already confirmed (`done`) is never
    reused: two sessions on the same day stay two sessions, each with its own numbers."""
    if prefer is not None and prefer.status in (ActivityStatus.EXPECTED, ActivityStatus.POSTPONED):
        return prefer                           # the report answers the reminder that was just sent
    # A report usually arrives the same day or within a few days of the session.
    recent = [a for a in activities if a.status in (ActivityStatus.EXPECTED, ActivityStatus.POSTPONED)
              and 0 < (when - a.on).days <= 3]
    if len(recent) == 1:
        return recent[0]
    for a in activities:
        if a.on == when and (a.status in (ActivityStatus.EXPECTED, ActivityStatus.POSTPONED)
                             or (a.status is ActivityStatus.HELD and not done(a))):
            return a
    a = Activity(description=text[:80] or "Activity", on=when, status=ActivityStatus.HELD)
    activities.append(a)
    return a


def receive(sub: Submission, activities: list[Activity], facts: FactStore, events: EventLog,
            *, consent_on_file: bool = False, prefer: Activity | None = None) -> IntakeResult:
    when = sub.received_at.astimezone(IST).date()                  # the founder's day: after midnight UTC is behind
    if re.search(r"\b(yesterday|last night)\b", sub.text, re.I):
        when -= timedelta(days=1)
    def confirmed(a: Activity) -> bool:
        f = facts.current(f"activity:{a.id}", "participant_count")
        return f is not None and f.status.value == "verified"

    activity = _link_activity(activities, when, sub.text, prefer, done=confirmed)
    activity.status = ActivityStatus.HELD
    subject = f"activity:{activity.id}"
    made: list[Fact] = []

    m = COUNT_PATTERN.search(sub.text)
    if m:
        approx = bool(m.group(1))
        made.append(facts.add(Fact(subject=subject, kind="participant_count", value=int(m.group(2)),
                                   source=f"submission:{sub.id}", writer=sub.sender,
                                   sensitivity=Sensitivity.INTERNAL, claim_level=ClaimLevel.E1,
                                   approximate=approx)))
    made.append(facts.add(Fact(subject=subject, kind="founder_note", value=sub.text,
                               source=f"submission:{sub.id}", writer=sub.sender,
                               sensitivity=Sensitivity.INTERNAL)))
    if sub.media:
        made.append(facts.add(Fact(subject=subject, kind="media_hashes", value=sub.media_hashes,
                                   source=f"submission:{sub.id}", writer="intake",
                                   sensitivity=Sensitivity.PARTICIPANT)))

    gaps = []
    if not m:
        gaps.append("how many students took part")
    if (sub.media or sub.media_refs) and not consent_on_file:
        gaps.append("guardian consent forms for the photos (faces will be blurred until then)")
    gaps.append("a photo of the attendance sheet, if you have one")

    rest = sub.text[m.end():] if m else ""
    others = [c[1] for c in COUNT_PATTERN.findall(rest)] or re.findall(r"\band (?:about )?(\d{1,4}) (?:at|in|"
    r"from)\b", rest)
    if others:
        gaps.insert(0, f"the total, if {' and '.join(others)} should be counted too (send one number)")
    count = next((f for f in made if f.kind == "participant_count"), None)
    ask = (f"Recorded \"{activity.description}\". "
           + (f"Confirm {count.value} students{' (you said about)' if count.approximate else ''}? "
              if count else "")
           + "Still missing: " + "; ".join(gaps) + ".")
    events.publish(Event(type="activity.submitted", source="intake", subjects=(subject,),
                         payload={"submission": sub.id}))
    return IntakeResult(activity, made, ask, gaps)
