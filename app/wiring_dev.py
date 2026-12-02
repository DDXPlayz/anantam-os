"""Wires the developer pipeline (self-expansion through approval) and the critic.

Chat (founder):
  new pipeline: name | department | goal      -> proposal card; on approval your Claude Code builds it
  pipelines                                   -> role cards and their status
  critique                                    -> ask the critic now (otherwise monthly)
"""
from __future__ import annotations

from datetime import time

from app.departments.critic import Critic
from app.departments.developer import Developer, PipelineCard
from app.workflows.scheduler import Job


def card_from(d: dict) -> PipelineCard:
    return PipelineCard(name=d["name"], department=d["department"], goal=d["goal"], status=d["status"],
                        request_id=d.get("request_id"), branch=d.get("branch", ""), summary=d.get("summary", ""),
                        created_at=d["created_at"], id=d["id"])


def attach_dev(org, context) -> None:
    org.developer = Developer(desk=org.desk, lane=org.lane, handoffs=org.handoffs, events=org.events,
                              notify_card=org.notify_card, notify_handoff=org.notify_handoff,
                              tell_founders=org.tell_founders)
    org.critic = Critic(org.facts, org.lane, context, org.tell_founders, org=org.settings.org_name)
    org.events.subscribe("approval.approved", org.developer.on_approved)
    org.events.subscribe("approval.rejected", org.developer.on_rejected)
    org.strategist.on_pipeline = lambda p: org.developer.propose(p.title, p.channels or "growth",
                                                                 f"{p.goal}. Why now: {p.why_now}")
    if org.journal is not None:
        for d in org.journal.records("pipeline"):
            c = card_from(d)
            org.developer.cards[c.id] = c

    def save(journal) -> None:
        for c in org.developer.cards.values():
            journal.put_record("pipeline", c.id, c)

    org.savers.append(save)

    def monthly_critic(now) -> None:
        if now.day <= 7:                              # first Saturday of the month
            org.critic.request()
            org.save_state()

    org.scheduler.add(Job("critic_monthly", time(11, 11), monthly_critic, weekday=5))

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower()
        if low.startswith("new pipeline:"):
            if not org.access.can(person, "decisions.founder"):
                return "Only the founder can start a new pipeline."
            parts = [p.strip() for p in text.split(":", 1)[1].split("|")]
            parts += [""] * (3 - len(parts))
            name, dept, goal = parts[:3]
            if not (name and goal):
                return "Format: new pipeline: name | department | goal"
            org.developer.propose(name, dept, goal)
            return "Proposal card sent. Approve it and your Claude Code builds it on its next lane run."
        if low in ("pipelines", "/pipelines"):
            cards = sorted(org.developer.cards.values(), key=lambda c: c.created_at)
            if not cards:
                return "No pipelines proposed yet."
            return "\n".join(f"- {c.name} ({c.department}): {c.status}" for c in cards)
        if low in ("critique", "/critique"):
            if not org.access.can(person, "decisions.founder"):
                return None
            org.critic.request()
            org.save_state()
            return "The critic will review on the next Claude lane run and send you honest notes."
        return None

    org.dispatcher.handlers.append(handler)
