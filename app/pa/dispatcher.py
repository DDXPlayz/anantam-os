"""Turns an inbound chat message into a PA reply (Blueprint V2.2, section 8).

Only people on the allowlist are treated as team. Everyone else gets one neutral line and
the message is logged; the PA never acts for an unknown sender.

Decisions and external commitments are read back first; nothing is recorded as decided
until the sender answers "yes".
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from app.channels.model import InboundMessage
from app.core.events import AuditLog, Event, EventLog
from app.core.facts import Fact, FactStore, Sensitivity
from app.intake.submissions import IntakeResult, Submission, receive
from app.pa.reminders import Activity, ActivityStatus, handle_reply, parse_new_date
from app.pa.speech_acts import Act, boundary_reply, classify
from app.pa.wake import split_wake

IST = timezone(timedelta(hours=5, minutes=30))
ACTIVITY_WORD = re.compile(r"\b(session|workshop|class|visit|demo|event|training|programme|program)\b", re.I)
FUTURE_CUE = re.compile(r"\b(will|have|has|is on|planned|upcoming|next|scheduled|hai|hoga|hogi|on|kal|tomorrow)\b",
                        re.I)
SCHEDULE_CHANGE = re.compile(r"\b(cancel(led)?|cancel ho gaya|nahi hua|didn'?t happen|postpone(d)?|"
                             r"rescheduled|moved to|shifted to|aage (badh|kar))", re.I)
REMINDER_REPLY = re.compile(r"\b(cancel(led)?|nahi hua|didn'?t happen|postpone(d)?|moved|shift(ed)?|aage|"
                            r"mute|stop reminding|band karo)\b", re.I)

if TYPE_CHECKING:
    from app.workflows.approvals import ApprovalDesk

YES = re.compile(r"^\s*(yes|y|haan|ha|han|ok|okay|confirm(ed)?|done|theek hai|thik hai)\s*[.!]*\s*$", re.I)
NUMBER_ONLY = re.compile(r"^\s*(?:it was\s+|actually\s+)?(\d{1,4})\s*"
                         r"(?:kids|students|children|bachche|bacche)?\s*[.!]*\s*$", re.I)
NO = re.compile(r"^\s*(no|n|nahi|nahin|cancel|wait|ruko)\s*[.!]*\s*$", re.I)


@dataclass
class PendingReadback:
    act: Act
    text: str


@dataclass
class Dispatcher:
    facts: FactStore
    events: EventLog
    audit: AuditLog
    team: dict[str, str]                       # "telegram:123" -> person id
    pa_name: str = "A.R.T.H.U.R."
    activities: list[Activity] = field(default_factory=list)
    pending: dict[str, PendingReadback] = field(default_factory=dict)
    pending_intake: dict[str, IntakeResult] = field(default_factory=dict)
    pending_upcoming: dict[str, Activity] = field(default_factory=dict)
    awaiting_reminder: dict[str, str] = field(default_factory=dict)     # chat key -> activity id
    desk: ApprovalDesk | None = None
    dashboard_link: Callable[[str], str | None] | None = None   # person -> one-time sign-in URL
    handlers: list = field(default_factory=list)   # (person, msg, text) -> reply | None, tried before classifying
    preprocessors: list = field(default_factory=list)   # (person, msg) -> reply | None; e.g. voice to text
    responder: Callable | None = None   # (person, act, text) -> reply | None: answers, research, filing
    replied_unknown: dict[str, str] = field(default_factory=dict)       # chat key -> date of last polite reply
    last_question: dict[str, tuple[str, datetime]] = field(default_factory=dict)   # person -> (tag, asked at)
    recent_session: dict[str, tuple[str, datetime]] = field(default_factory=dict)  # chat key -> confirmed activity
    last_reply: dict[str, str] = field(default_factory=dict)       # person -> what I said last
    media_acks: dict[str, str] = field(default_factory=dict)       # chat key -> activity already acknowledged
    did: Callable = lambda *a, **k: None   # (person, kind, words, **data): what "undo" can take back
    on_unknown: Callable | None = None     # (chat key, msg) -> reply | None: invite codes from new members
    on_turn: Callable | None = None        # (person, said, reply, ai=, sensitive=): the conversation memory
    maybe_report: dict[str, str] = field(default_factory=dict)     # chat key -> words that may be a report
    turn_notes: dict[str, set] = field(default_factory=dict)       # chat key -> {"ai", "sensitive"} for this turn

    # A yes/no or follow-up answers only the most recent question asked, and only for 12 hours.
    def expect(self, person: str, tag: str) -> None:
        self.last_question[person] = (tag, datetime.now(timezone.utc))

    def expecting(self, person: str, tag: str, hours: float = 12) -> bool:
        q = self.last_question.get(person)
        return q is not None and q[0] == tag and datetime.now(timezone.utc) - q[1] < timedelta(hours=hours)

    @staticmethod
    def key(msg: InboundMessage) -> str:
        return f"{msg.channel}:{msg.sender}"

    def handle(self, msg: InboundMessage) -> str | None:
        k = self.key(msg)
        self.turn_notes[k] = set()
        reply = self._handle(msg)
        person = self.team.get(k)
        if reply and person and len(reply) > 12:            # "Okay." isn't worth saying again
            self.last_reply[person] = reply
        notes = self.turn_notes.pop(k, set())
        if reply and person and self.on_turn is not None:
            said = msg.text or (f"(tapped: {msg.button_reply.split(':', 1)[0]})" if msg.button_reply else "")
            self.on_turn(person, said, reply, ai="ai" in notes,
                         sensitive="sensitive" in notes or msg.has_media, button=msg.button_reply or "")
        if msg.heard and reply:
            return f'Heard: "{msg.heard[:300]}"' + "\n\n" + reply
        return reply

    def _handle(self, msg: InboundMessage) -> str | None:
        k = self.key(msg)
        person = self.team.get(k)
        # Wake word: in a group the PA answers only when called by name (or a button it sent).
        addressed, rest = split_wake(msg.text, self.pa_name)
        if msg.group and not addressed and not msg.button_reply:
            return None
        if addressed:
            msg.text = rest if rest or msg.has_media else "hi"    # just the name: answer like a greeting
        if not self.team:
            # Setup mode: no team yet, so nothing can be done; tell the sender their own id.
            return (f"Setup: your id is {k}. Put it in TEAM_IDS in the secret file "
                    f"(e.g. TEAM_IDS={k}=founder and TEAM_ROLES=founder=founder), then restart.")
        if person is None:
            if self.on_unknown is not None and not msg.group:
                joined = self.on_unknown(k, msg)          # "join <invite code>" from a new team member
                if joined is not None:
                    return joined
            self.audit.record(actor=k, action="inbound.unknown_sender", target=msg.channel,
                              result="ignored")
            day = msg.received_at.date().isoformat()
            if msg.group or self.replied_unknown.get(k) == day:
                return None                       # one polite reply a day: no ping-pong, no flooding
            self.replied_unknown[k] = day
            return "Thanks for your message. Someone from the team will get back to you."

        if msg.edited:
            # The first version has been acted on already; taking the new one as a new message would do it twice.
            return ("I saw you edited a message, but I'd already read the first version. Send the change as a new "
                    "message, for example \"actually it was 45 students\" or \"make it shorter\".")
        for pre in self.preprocessors:
            early = pre(person, msg)
            if early is not None:
                return early
        if msg.heard:                     # "Arthur, ..." spoken in a voice note
            said, rest = split_wake(msg.text, self.pa_name)
            if said:
                msg.text = rest

        text = (msg.button_reply or msg.text or "").strip()

        # 0a. Dashboard sign-in link.
        if text.lower().lstrip("/") in ("dashboard", "dash") or (
                len(text) < 50 and re.search(r"\bdashboard\b", text.lower())
                and not text.lower().startswith(("notes", "lead", "campaign", "new pipeline"))):
            link = self.dashboard_link(person) if self.dashboard_link else None
            if link is None:
                return "The dashboard isn't online yet."
            return f"Your sign-in link (works once, for 10 minutes): {link}"

        # 0b. Approval buttons, and the note that follows a "Change" tap.
        if self.desk is not None:
            if msg.button_reply:
                reply = self.desk.handle_button(person, msg.button_reply)
                if reply is not None:
                    if reply.startswith("What should change"):
                        self.expect(person, "change_note")
                    return reply
            elif text and self.expecting(person, "change_note"):
                reply = self.desk.handle_note(person, text)
                if reply is not None:
                    self.last_question.pop(person, None)
                    return reply

        # 0c. Department commands and hand-off buttons.
        for handler in self.handlers:
            reply = handler(person, msg, text)
            if reply is not None:
                return reply

        # 1. Answer to a read-back?
        if k in self.pending and (YES.match(text) or NO.match(text)) and self.expecting(person, "readback"):
            pr = self.pending.pop(k)
            self.last_question.pop(person, None)
            if NO.match(text):
                return "Okay, not recorded. Tell me what to change."
            kind = "decision" if pr.act is Act.DECISION else "commitment"
            f = self.facts.add(Fact(subject=f"person:{person}", kind=kind, value=pr.text,
                                    source=f"{msg.channel}:{msg.message_id}", writer=person,
                                    sensitivity=Sensitivity.INTERNAL))
            self.facts.verify(f.id, by=person, human=True)
            self.events.publish(Event(type=f"{kind}.recorded", source="pa",
                                      subjects=(f"person:{person}",), payload={"fact": f.id}))
            self.did(person, "fact", f"recorded as a {kind}: {pr.text}", id=self.facts.current(
                f"person:{person}", kind).id)
            due = parse_new_date(pr.text.lower(), msg.received_at.astimezone(IST).date())
            if kind == "commitment" and due is not None and due > msg.received_at.astimezone(IST).date():
                return f"Recorded as a commitment. I'll remind you the day before ({due:%a %d %b})."
            return f"Recorded as a {kind}."

        # 1b. Answer to "Confirm N students?" after a report.
        if k in self.pending_intake and self.expecting(person, "intake", hours=72):
            self._note(k, "sensitive")
            reply = self._confirm_intake(k, person, text)
            if reply is not None:
                return reply

        # 1c. Answer to "I'll note an upcoming session ...".
        if k in self.pending_upcoming and (YES.match(text) or NO.match(text)) and self.expecting(person, "upcoming"):
            a = self.pending_upcoming.pop(k)
            self.last_question.pop(person, None)
            if NO.match(text):
                return "Okay, not noted."
            self.activities.append(a)
            self.events.publish(Event(type="activity.expected", source="pa", subjects=(f"activity:{a.id}",),
                                      payload={"by": person, "on": a.on.isoformat()}))
            self._noted(person, a, None)
            return f"Noted for {a.on:%a %d %b}. I'll check in afterwards for photos and numbers."

        # 1c'. Answer to "Is that a session report?": only a yes starts the intake.
        if k in self.maybe_report and (YES.match(text) or NO.match(text)) and self.expecting(person, "maybe_report"):
            said = self.maybe_report.pop(k)
            self.last_question.pop(person, None)
            if NO.match(text):
                return "Okay, nothing recorded."
            return self._report(k, person, said, msg, self._awaited(k))

        # 1d. Reply to a "did it happen?" reminder: cancelled, postponed or mute.
        today = msg.received_at.astimezone(IST).date()
        awaited = self._awaited(k)
        date_only = (awaited is not None and len(text) < 25 and not REMINDER_REPLY.search(text)
                     and parse_new_date(text.lower(), today) is not None)
        if awaited is not None and (REMINDER_REPLY.search(text) or date_only) and not msg.has_media:
            before = self._state(awaited)
            reply = handle_reply(awaited, f"postponed to {text}" if date_only else text, today)
            self._noted(person, awaited, before)
            if not reply.endswith("Which day is it now?"):      # keep listening for the new date
                self.awaiting_reminder.pop(k, None)
            self.events.publish(Event(type=f"activity.{awaited.status.value}", source="pa",
                                      subjects=(f"activity:{awaited.id}",), payload={"by": person}))
            return reply

        # 1e. "X postponed / cancelled" said on its own: update that upcoming session, never record a report. It has to
        # be about a session (its kind, or words of one I'm keeping track of); "cancel my gym plan" is just talk.
        if SCHEDULE_CHANGE.search(text) and not msg.has_media and self._about_a_session(text):
            return self._schedule_change(person, text, today)

        # 2. Classify.
        c = classify(text, has_media=msg.has_media)
        if c.crosses_boundary:
            return boundary_reply(self.pa_name)

        if c.act is Act.REPORT and msg.has_media and not text:
            # Photos without words: phones send a batch as many messages. They belong to the session just
            # reported (still awaiting confirmation) or confirmed in the last 3 hours, not to a new report.
            target = self.pending_intake[k].activity.id if k in self.pending_intake else None
            if target is None and k in self.recent_session:
                aid, at = self.recent_session[k]
                target = aid if datetime.now(timezone.utc) - at < timedelta(hours=3) else None
            if target is not None:
                self.events.publish(Event(type="media.pending", source="pa", subjects=(f"activity:{target}",),
                                          payload={"channel": msg.channel, "ids": list(msg.media_ids),
                                                   "kinds": list(msg.media_kinds)}))
                first = self.media_acks.get(k) != target
                self.media_acks[k] = target
                return "Got the photos: they're added to this session." if first else None

        if c.act is Act.REPORT and c.unsure and not msg.has_media:
            # It sounds like a report, but not clearly: the intake records things, so ask first.
            self.maybe_report[k] = text
            self.expect(person, "maybe_report")
            return ("Is that a report on a session that's happened? Reply yes and I'll record it (you confirm the "
                    "numbers first), or no and we'll just talk.")

        if c.act is Act.REPORT:
            return self._report(k, person, text, msg, awaited)

        # 2b. Telling the PA about a session you've already planned: noted after a read-back.
        upcoming = self._upcoming(text, today)
        if upcoming is not None and c.act not in (Act.QUESTION, Act.DECISION, Act.COMMITMENT, Act.DISCUSSION):
            self.pending_upcoming[k] = upcoming
            self.expect(person, "upcoming")
            return (f"I'll note an upcoming session on {upcoming.on:%a %d %b}: \"{upcoming.description}\". "
                    "Reply yes to note it.")

        if c.needs_readback:
            self.pending_intake.pop(k, None)
            self.pending[k] = PendingReadback(c.act, text)
            self.expect(person, "readback")
            label = "a decision" if c.act is Act.DECISION else "a commitment to someone outside"
            return f"I'll record this as {label}: \"{text}\". Reply yes to confirm or no to change it."

        self.events.publish(Event(type=f"pa.{c.act.value}", source="pa",
                                  subjects=(f"person:{person}",), payload={"text": text}))
        if self.responder is not None:
            smart = self.responder(person, c.act, text)
            if smart is not None:
                self._note(k, "ai")
                return smart
        replies = {
            Act.BRAINSTORM: "Noted as an idea, nothing decided. Want me to look into it?",
            Act.QUESTION: "Looking into it.",
            Act.EXPLORATION: "On it. I'll research this and send what I find.",
            Act.INSTRUCTION: "Got it. Working on it.",
            Act.PROPOSAL: "Noted as a proposal. Say \"decided\" when it's final.",
            Act.DISCUSSION: "Tell me a little more and I'll give you my view.",
            Act.STATEMENT: "I'm listening.",
        }
        return replies.get(c.act, "Noted.")

    def _note(self, k: str, what: str) -> None:
        self.turn_notes.setdefault(k, set()).add(what)

    def _report(self, k: str, person: str, text: str, msg: InboundMessage, awaited: Activity | None) -> str:
        """A session report: intake records it as unconfirmed and asks the founder to confirm the numbers."""
        self._note(k, "sensitive")
        r = receive(Submission(sender=person, text=text, received_at=msg.received_at,
                               media_refs=list(msg.media_ids)),
                    self.activities, self.facts, self.events, prefer=awaited)
        if msg.has_media:
            # The files are fetched by the media job; intake records the text now.
            self.events.publish(Event(type="media.pending", source="pa",
                                      subjects=(f"activity:{r.activity.id}",),
                                      payload={"channel": msg.channel, "ids": list(msg.media_ids),
                                               "kinds": list(msg.media_kinds)}))
        self.awaiting_reminder.pop(k, None)
        self.pending.pop(k, None)
        self.pending_intake[k] = r
        self.expect(person, "intake")
        return r.confirmation_prompt + " Reply yes, or send the right number."

    def _about_a_session(self, text: str) -> bool:
        if ACTIVITY_WORD.search(text) or re.search(r"\b(aaj|today)\b.*\b(cancel|nahi hua)", text, re.I):
            return True
        said = set(re.findall(r"[a-z0-9]{4,}", text.lower())) - {"cancel", "cancelled", "postponed", "moved",
                                                                  "shifted", "rescheduled", "today", "tomorrow"}
        return any(said & set(re.findall(r"[a-z0-9]{4,}", a.description.lower())) for a in self.activities
                   if a.status in (ActivityStatus.EXPECTED, ActivityStatus.POSTPONED))

    @staticmethod
    def _state(a: Activity) -> list:
        return [a.status.value, a.on.isoformat(), a.muted]

    def _noted(self, person: str, a: Activity, before: list | None) -> None:
        after = self._state(a)
        if after != before:
            what = "noted" if before is None else a.status.value
            self.did(person, "activity", f"session \"{a.description[:60]}\" {what} ({a.on:%d %b})",
                     id=a.id, before=before, after=after)

    def _schedule_change(self, person: str, text: str, today) -> str:
        """The founder tells the PA a session moved or was cancelled. Only records what they say."""
        open_ = [a for a in self.activities if a.status in (ActivityStatus.EXPECTED, ActivityStatus.POSTPONED)
                 and (a.on - today).days >= -3]
        words = {w for w in re.findall(r"[a-z0-9]{3,}", text.lower())} - {
            "the", "session", "workshop", "class", "postponed", "cancelled", "cancel", "today", "aaj", "ho",
            "gaya", "moved", "shifted", "rescheduled", "and", "for"}

        def score(a: Activity) -> int:
            return len(words & set(re.findall(r"[a-z0-9]{3,}", a.description.lower())))
        ranked = sorted(open_, key=lambda a: (-score(a), abs((a.on - today).days)))
        if re.search(r"\b(aaj|today|abhi)\b", text.lower()):
            ranked = [a for a in ranked if a.on == today]          # "today" means today's session only
        if not ranked:
            return ("Okay, noted. I didn't have that session down as upcoming, so there's nothing to change. "
                    "Tell me about sessions ahead of time (e.g. 'workshop at X on 5/12') and I'll keep track.")
        if len(ranked) > 1 and score(ranked[0]) == score(ranked[1]) and ranked[0].on != today:
            names = "; ".join(f"{a.description[:40]} ({a.on:%d %b})" for a in ranked[:3])
            return f"Which session do you mean? I have: {names}. Mention the school or the date."
        if score(ranked[0]) == 0 and abs((ranked[0].on - today).days) > 1:
            a = ranked[0]
            return (f"Do you mean \"{a.description[:50]}\" on {a.on:%a %d %b}? Mention the school or the date "
                    "so I change the right one.")
        a = ranked[0]
        before = self._state(a)
        reply = handle_reply(a, text, today)
        self._noted(person, a, before)
        self.events.publish(Event(type=f"activity.{a.status.value}", source="pa", subjects=(f"activity:{a.id}",),
                                  payload={"by": person}))
        return reply

    def _awaited(self, k: str) -> Activity | None:
        aid = self.awaiting_reminder.get(k)
        return next((a for a in self.activities if a.id == aid), None) if aid else None

    @staticmethod
    def _upcoming(text: str, today) -> Activity | None:
        """Only records what the founder says is already planned. It never suggests dates."""
        if not (ACTIVITY_WORD.search(text) and FUTURE_CUE.search(text)):
            return None
        when = parse_new_date(text.lower(), today)
        if when is None or when < today:
            return None
        return Activity(description=text[:120], on=when, status=ActivityStatus.EXPECTED)

    def _confirm_intake(self, k: str, person: str, text: str) -> str | None:
        r = self.pending_intake[k]
        count = next((f for f in r.facts if f.kind == "participant_count"), None)
        subject = f"activity:{r.activity.id}"
        m = NUMBER_ONLY.match(text)
        if YES.match(text):
            if count is not None and self.facts.is_current(count.id):
                self.facts.verify(count.id, by=person, human=True)
        elif m:
            if count is not None and self.facts.is_current(count.id):
                self.facts.correct(count.id, int(m.group(1)), by=person)
            else:
                self.facts.add(Fact(subject=subject, kind="participant_count", value=int(m.group(1)),
                                    source=f"confirmation:{person}", writer=person,
                                    sensitivity=Sensitivity.INTERNAL, approximate=False))
                cur = self.facts.current(subject, "participant_count")
                self.facts.verify(cur.id, by=person, human=True)
        elif NO.match(text):
            self.pending_intake.pop(k)
            return "Okay, left unconfirmed. Send the right number whenever you have it."
        else:
            return None                         # something else: handle as a normal message
        self.pending_intake.pop(k)
        self.last_question.pop(person, None)
        self.recent_session[k] = (r.activity.id, datetime.now(timezone.utc))
        self.events.publish(Event(type="activity.confirmed", source="pa", subjects=(subject,),
                                  payload={"by": person}))
        final = self.facts.current(subject, "participant_count")
        self.did(person, "", "confirmed the session report", how="reports stay on the record. Say 'actually it was 45 "
                 "students' to correct the number, or reject the draft that comes from it.")
        n = f" with {final.value} students" if final is not None else ""
        return f"Confirmed{n}. I'll draft a post and send it for approval."
