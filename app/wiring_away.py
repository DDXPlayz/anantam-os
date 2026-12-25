"""Away mode from chat (task F).

  I'm away until Sunday       -> only urgent items reach you; everything else waits for one daily digest
  I'm away for 3 days | I'm away (until you say you're back)
  I'm back                    -> away mode ends, with what was held since the last digest

Nothing about the work changes: autonomy carries on within mandates and standing approvals, and an acting founder
(wiring_team: "acting founder: Name until 15/12") already holds founder access, so they get the approval cards and
can act on them. Only what reaches the away founder's own chat changes:
  - urgent items (app.pa.away.urgent_reason) go out at once, marked as urgent;
  - everything else is held and sent as one digest at the morning brief's time, instead of the brief;
  - while the founder is talking to the PA, replies and the cards they ask for go out as normal.
Messages are held here, never at the gate: this changes who hears about the work, not what the work may do.
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone

from app.channels.model import OutboundMessage
from app.core.events import Event
from app.core.floor import staying
from app.pa.away import is_back, parse_away, urgent_reason
from app.pa.dispatcher import IST

PRESENT = timedelta(minutes=10)      # talking to the PA: replies and asked-for cards go out as normal
COPY_PART = re.compile(r"^[^\n]{1,40}:\n\n")     # a hand-off's copy text ("Their message:\n\n...")
MAX_HELD = 200
SHOWN = 12


def attach_away(org, clock=lambda: datetime.now(timezone.utc)) -> None:
    away: dict[str, dict] = {}        # person -> {"since", "back_on", "held": [...], "urgent": n}
    seen: dict[str, datetime] = {}    # person -> when they last messaged the PA
    pending: list[tuple[str, OutboundMessage]] = []
    mode = {"brief": False}
    org.away = away
    org.away_clock = clock            # tests move time forward through this

    # -- state ----------------------------------------------------------------------
    def restore() -> None:
        if org.journal is None:
            return
        for d in org.journal.records("away"):
            away.update(d.get("people", {}))

    def save(journal) -> None:
        journal.put_record("away", "state", {"people": away})

    org.savers.append(save)
    restore()

    def present(person: str) -> bool:
        last = seen.get(person)
        return last is not None and org.away_clock() - last < PRESENT

    # -- holding messages -------------------------------------------------------------
    send = org.outbox.send

    def held_send(channel: str, to: str, text: str, buttons: list | None = None,
                  media: list | None = None) -> OutboundMessage:
        person = org.dispatcher.team.get(f"{channel}:{to}")
        if person in away and not present(person):
            m = OutboundMessage(channel, to, text, list(buttons or []), list(media or []))
            pending.append((person, m))
            return m
        return send(channel, to, text, buttons, media=media)

    org.outbox.send = held_send

    handle = org.dispatcher.handle

    def handle_and_note(msg):
        person = org.dispatcher.team.get(org.dispatcher.key(msg))
        if person is not None:
            seen[person] = org.away_clock()
        return handle(msg)

    org.dispatcher.handle = handle_and_note

    def groups(items: list[tuple[str, OutboundMessage]]) -> list[tuple[str, list[OutboundMessage]]]:
        """A card and the copy text sent right after it are one item: urgent or held together."""
        out: list[tuple[str, list[OutboundMessage]]] = []
        for person, m in items:
            last = out[-1] if out else None
            if (last and last[0] == person and not m.buttons and last[1][0].buttons
                    and COPY_PART.match(m.text)):
                last[1].append(m)
            else:
                out.append((person, [m]))
        return out

    def triage() -> None:
        now = org.away_clock()
        expire(now)
        waiting = pending[:]
        pending.clear()
        today = now.astimezone(IST).date()
        for person, msgs in groups(waiting):
            state = away.get(person)
            if state is None:                              # away mode ended meanwhile: send as normal
                org.outbox.messages.extend(msgs)
                continue
            if mode["brief"]:
                continue                                   # the digest replaces the morning brief
            reason = urgent_reason("\n\n".join(m.text for m in msgs), today)
            if reason is not None:
                msgs[0].text = f"Urgent while you're away ({reason}):\n\n{msgs[0].text}"
                org.outbox.messages.extend(msgs)
                state["urgent"] = state.get("urgent", 0) + 1
                org.events.publish(Event(type="away.escalated", source="away",
                                         payload={"person": person, "reason": reason}))
                continue
            state["held"].append({"at": now.isoformat(), "card": bool(msgs[0].buttons),
                                  "text": msgs[0].text[:1000]})
            del state["held"][:-MAX_HELD]

    deliver = org.deliver

    def deliver_after_triage() -> int:
        triage()
        return deliver()

    org.deliver = deliver_after_triage

    # -- the digest ----------------------------------------------------------------------
    def acting_for(person: str, now: datetime) -> list[tuple[str, datetime | None]]:
        return sorted({(g.person_id, g.valid_to) for g in org.access.grants
                       if g.reason == "delegation" and g.granted_by == person
                       and g.permission == "decisions.founder" and g.active(now)}, key=lambda pv: pv[0])

    def digest(person: str, now: datetime, heading: str) -> str:
        state = away[person]
        held, urgent = state["held"], state.get("urgent", 0)
        lines = [heading]
        if urgent:
            lines.append(f"Sent to you straight away: {urgent} urgent item(s).")
        for name, until in acting_for(person, now):
            end = f" until {(until - timedelta(seconds=1)).astimezone(IST):%a %d %b}" if until else ""
            lines.append(f"{name} is acting founder{end}: they get the approval cards and can decide them.")
        decisions = [r for r in org.desk.pending() if org.access.can(person, r.needs)]
        if decisions:
            lines.append(f"Waiting for a decision: {len(decisions)}. Say \"yes\" when you want them.")
            org.dispatcher.expect(person, "show_waiting")
        if held:
            lines.append(f"\nWhat came in ({len(held)}):")
            for h in held[-SHOWN:]:
                first = next((ln.strip() for ln in h["text"].splitlines() if ln.strip()), "")
                lines.append(f"- {'Card: ' if h['card'] else ''}{first[:110]}")
            if len(held) > SHOWN:
                lines.append(f"(and {len(held) - SHOWN} earlier)")
        if not held and not decisions and not urgent:
            lines.append("All quiet: nothing came in that needs you.")
        state["held"], state["urgent"] = [], 0
        return "\n".join(lines)

    def tell(person: str, text: str) -> None:
        ids = org.chat_ids(person)
        if ids:
            send(ids[0][0], ids[0][1], text)

    def back_on_of(state: dict):
        return datetime.fromisoformat(state["back_on"]).date() if state.get("back_on") else None

    def end(person: str, now: datetime, heading: str) -> str:
        text = digest(person, now, heading)
        away.pop(person, None)
        org.events.publish(Event(type="away.off", source="away", payload={"person": person}))
        return text

    def expire(now: datetime) -> None:
        today = now.astimezone(IST).date()
        for person in [p for p, s in away.items() if back_on_of(s) and today >= back_on_of(s)]:
            tell(person, end(person, now, f"Welcome back, {org.address(person)}. Away mode has ended. "
                                         "Since the last digest:"))

    org.end_away = lambda person, heading: end(person, org.away_clock(), heading)

    def morning(now: datetime) -> None:
        triage()
        if not away:
            return brief(now)
        mode["brief"] = True
        try:
            with staying():                                # nobody else's work may see this mode
                brief(now)                                 # others still get their brief
        finally:
            mode["brief"] = False
        for person in list(away):
            back = back_on_of(away[person])
            until = f" (back {back:%a %d %b})" if back else ""
            tell(person, digest(person, now, f"Your daily digest, {now.astimezone(IST):%a %d %b}{until}."))
        org.deliver()

    for job in org.scheduler.jobs:
        if job.name == "morning_brief":
            brief, job.run = job.run, morning
            break
    else:                                                  # no brief job: the digest still goes out
        from app.workflows.scheduler import Job
        brief = lambda now: None                           # noqa: E731
        org.scheduler.add(Job("away_digest", time(8, 17), morning))

    # -- chat ---------------------------------------------------------------------------------
    def handler(person: str, msg, text: str) -> str | None:
        now = org.away_clock()
        if is_back(text):
            if person not in away:
                return "You weren't in away mode, so nothing was held back."
            org.undo.did(person, "away", "away mode off", before={k: away[person][k] for k in ("since", "back_on")})
            reply = end(person, now, f"Welcome back, {org.address(person)}. Away mode is off. Since the last digest:")
            org.save_state()
            return reply
        matched, back_on, problem = parse_away(text, now.astimezone(IST).date())
        if not matched:
            return None
        if not org.access.can(person, "decisions.founder"):
            return "Away mode is for founders. Tell a founder if you'll be away."
        if problem:
            return problem
        before = dict(away[person]) if person in away else None
        away[person] = {"since": now.isoformat(), "back_on": back_on.isoformat() if back_on else None,
                        "held": away.get(person, {}).get("held", []), "urgent": away.get(person, {}).get("urgent", 0)}
        org.events.publish(Event(type="away.on", source="away",
                                 payload={"person": person, "back_on": away[person]["back_on"]}))
        org.save_state()
        if before is None:
            org.undo.did(person, "away", "away mode on", before=None)
        when = f"until {back_on:%a %d %b}" if back_on else "until you say \"I'm back\""
        acting = acting_for(person, now)
        cover = (f"{', '.join(n for n, _ in acting)} is acting founder and gets the approval cards."
                 if acting else "No acting founder is set, so approvals wait for you. To hand over, say "
                                "\"acting founder: Name until 15/12\".")
        return (f"Away mode is on {when}. Work carries on within your mandates and standing approvals. "
                "I'll only bring you urgent things: money, legal or registration, anything about children, press, "
                "a lead asking for a call within 48 hours, and system failures. Everything else comes as one "
                f"digest each morning. {cover} Enjoy the break, {org.address(person)}.")

    org.dispatcher.handlers.insert(0, handler)
