"""Results and wins: follow up on submitted applications, record outcomes, and celebrate wins publicly.

  result: <opportunity name> | won / shortlisted / not selected | note
A win (award or partnership) becomes a verified fact and a celebration post draft (branded graphic) for approval.
"""
from __future__ import annotations

import os
from datetime import datetime, time, timedelta, timezone

from app.core.events import Event
from app.core.facts import ClaimLevel, Fact, Sensitivity
from app.gate.outbound import OutboundAction
from app.media.cover import BrandKit, make_announcement
from app.workflows.scheduler import Job

IST = timezone(timedelta(hours=5, minutes=30))
OUTCOMES = {"won": "won", "winner": "won", "selected": "won", "shortlisted": "shortlisted",
            "not selected": "not selected", "rejected": "not selected", "lost": "not selected"}


def attach_wins(org, env: dict[str, str]) -> None:
    kit = BrandKit.from_env(env)
    asked: dict[str, str] = {}                 # opportunity id -> date last asked

    if org.journal is not None:
        for d in org.journal.records("wins"):
            asked.update(d.get("asked", {}))
    org.savers.append(lambda journal: journal.put_record("wins", "state", {"asked": asked}))

    def celebrate(fact: Fact, title: str, subtitle: str) -> None:
        out = os.path.join(str(org.media.root), "safe", f"win-{fact.id[:12]}.jpg")
        try:
            make_announcement(title, subtitle, out, kit)
        except (OSError, ValueError) as exc:
            org.media_errors.append(f"announcement: {exc}")
            return
        card = org.media.add_cover(out, None)
        text = (f"{title}\n\n{subtitle}. Thank you to everyone who made this possible: our students, partner "
                f"schools and team.\n\n{org.settings.hashtags}")
        res = org.desk.submit(OutboundAction("post", "instagram", tier=2, fact_claims={fact.id: ClaimLevel.E1}),
                              text, "ai:social (celebration)", media=[card.id])
        if res.request is not None:
            org.notify_card(res.request, res.notify)

    def on_lead_won(e: Event) -> None:
        lead = org.outreach.leads.get(e.payload.get("lead"))
        if lead is None:
            return
        fact = org.facts.current(f"org:{lead.org}", "partnership")
        if fact is not None:
            celebrate(fact, f"Welcome, {lead.org}!", f"{lead.org} is now an Anantam partner")

    org.events.subscribe("lead.won", lambda e: (on_lead_won(e), org.deliver()))

    def ask_results(now: datetime) -> int:
        """About 4 weeks after the deadline (or submission), ask once a week whether a result came in."""
        n = 0
        today = now.astimezone(IST).date()
        for o in org.opportunities.items.values():
            if o.status.value != "submitted":
                continue
            due = (o.deadline or today) + timedelta(days=28)
            last = asked.get(o.id)
            if today >= due and (last is None or (today - datetime.fromisoformat(last).date()).days >= 7):
                asked[o.id] = today.isoformat()
                org.tell_founders(f"Any news from {o.name}? Reply 'result: {o.name} | won' (or shortlisted, "
                                  "not selected).")
                n += 1
        if n:
            org.deliver()
        return n

    org.ask_results = ask_results
    org.scheduler.add(Job("opportunity_results", time(10, 7), ask_results))

    def handler(person: str, msg, text: str) -> str | None:
        if not text.lower().startswith("result:"):
            return None
        if not org.access.can(person, "opportunities.view"):
            return None
        parts = [p.strip() for p in text.split(":", 1)[1].split("|")]
        parts += [""] * (3 - len(parts))
        name, outcome_word, note = parts[:3]
        outcome = OUTCOMES.get(outcome_word.lower())
        matches = [o for o in org.opportunities.items.values() if name and name.lower() in o.name.lower()]
        if outcome is None or len(matches) != 1:
            return "Format: result: <opportunity name> | won / shortlisted / not selected | optional note"
        o = matches[0]
        asked[o.id] = "9999-12-31"                       # stop asking
        fact = org.facts.add(Fact(subject=f"opportunity:{o.id}", kind="outcome",
                                  value=f"{o.name}: {outcome}" + (f" ({note})" if note else ""),
                                  source=f"chat:{person}", writer=person, sensitivity=Sensitivity.INTERNAL))
        fact = org.facts.verify(fact.id, by=person, human=True)
        org.events.publish(Event(type="opportunity.result", source="wins",
                                 payload={"opportunity": o.id, "outcome": outcome}))
        if outcome == "won":
            celebrate(fact, f"We won: {o.name}!", f"{org.settings.org_name} · {datetime.now(IST):%B %Y}")
            org.save_state()
            return "Congratulations! Recorded, and a celebration post is waiting for your approval."
        org.save_state()
        return f"Recorded: {o.name}, {outcome}. The strategist and critic will take it into account."

    org.dispatcher.handlers.append(handler)
