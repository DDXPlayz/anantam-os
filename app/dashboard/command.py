"""The command center's data: one JSON picture of what the signed-in person may see, and a pulse for live updates.

Everything here reads; nothing acts. Actions go through the same paths as the classic dashboard and chat (the
approval desk, hand-offs and the dispatcher), so permissions, the gate and the router rules stay where they are.
Built with the floor (AppState.run), so it never sees the organisation half-changed.

The page asks for this picture again whenever the pulse moves: an event was published, a message was queued or a
dashboard action ran. That is what keeps the lists current without reloading the page.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

from app.dashboard import views

LIVE = ("replied", "with_human", "meeting")


class Pulse:
    """A counter that moves whenever something may have changed. Cheap to read from any thread."""

    def __init__(self) -> None:
        self._n = 0
        self._lock = threading.Lock()

    def bump(self, *_args) -> None:
        with self._lock:
            self._n += 1

    @property
    def version(self) -> int:
        return self._n


def attach_pulse(state) -> Pulse:
    """One pulse per app: every published event moves it."""
    pulse = getattr(state, "pulse", None)
    if pulse is None:
        pulse = Pulse()
        state.pulse = pulse
        events = getattr(state.dispatcher, "events", None)
        if events is not None and hasattr(events, "listeners"):
            events.listeners.append(pulse.bump)
    return pulse


def fingerprint(state) -> tuple[int, int]:
    """What the event stream watches: the pulse, plus queued messages (the outbox never publishes events)."""
    pulse = getattr(state, "pulse", None)
    notices = getattr(getattr(state, "org", None), "notices", None)
    return (pulse.version if pulse else 0, len(state.outbox.messages) + (len(notices.items) if notices else 0))


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _leads(org, person: str) -> dict | None:
    outreach = getattr(org, "outreach", None) if org is not None else None
    if outreach is None or not (org.access.can(person, "leads.view") or org.access.can(person, "outreach.view")):
        return None
    from app.departments.outreach import REPLY_LABEL, funnel_words
    dept_of = getattr(outreach, "department_of", None) or (lambda _ld: None)
    departments = []
    for dept in sorted({dept_of(ld) or "other" for ld in outreach.leads.values()}):
        f = outreach.funnel(dept)
        departments.append({"name": dept, "funnel": f, "words": funnel_words(f)})
    total = outreach.funnel()
    promising = [{"org": ld.org, "contact": ld.contact_name, "reply": REPLY_LABEL.get(ld.reply_kind, ld.reply_kind),
                  "stage": ld.stage.value, "owner": ld.owner, "department": dept_of(ld) or "other"}
                 for ld in outreach.promising_leads()][:20]
    active = sorted((ld for ld in outreach.leads.values()
                     if ld.stage.value in ("queued", "contacted", "replied", "with_human")),
                    key=lambda ld: (ld.stage.value != "replied", str(ld.next_on or "")))
    rows = [{"org": ld.org, "stage": ld.stage.value.replace("_", " "), "next": _iso(ld.next_on),
             "owner": ld.owner, "reply": REPLY_LABEL.get(ld.reply_kind, ld.reply_kind)} for ld in active[:25]]
    return {"total": total, "words": funnel_words(total), "departments": departments, "promising": promising,
            "rows": rows, "stages": {k: v for k, v in outreach.pipeline_counts().items() if v}}


def _calls(org, person: str) -> dict | None:
    outreach = getattr(org, "outreach", None) if org is not None else None
    if outreach is None or not org.access.can(person, "leads.view") and not org.access.can(person, "leads.handle"):
        return None
    from app.departments.scheduling import slot_words
    now = datetime.now(timezone.utc)
    leads = list(outreach.leads.values())
    agreed = sorted((ld for ld in leads if ld.meeting_at and datetime.fromisoformat(ld.meeting_at) > now),
                    key=lambda ld: ld.meeting_at)
    return {
        "agreed": [{"org": ld.org, "at": ld.meeting_at, "when": slot_words(datetime.fromisoformat(ld.meeting_at))}
                   for ld in agreed],
        "offered": [{"org": ld.org, "slots": [slot_words(datetime.fromisoformat(s)) for s in ld.proposed_slots]}
                    for ld in leads if ld.proposed_slots and not ld.meeting_at],
        "waiting": [{"org": ld.org} for ld in leads if ld.reply_kind == "wants_call" and not ld.proposed_slots
                    and not ld.meeting_at and ld.stage.value in ("replied", "with_human")],
        "can_answer": org.access.can(person, "leads.handle"),
    }


def _away(org, person: str) -> dict | None:
    away = getattr(org, "away", None) if org is not None else None
    if away is None or not org.access.can(person, "decisions.founder"):
        return None
    mine = away.get(person)
    now = datetime.now(timezone.utc)
    acting = sorted({g.person_id for g in org.access.grants
                     if g.reason == "delegation" and g.granted_by == person
                     and g.permission == "decisions.founder" and g.active(now)})
    if mine is None:
        return {"on": False, "acting": acting}
    return {"on": True, "since": mine.get("since"), "back_on": mine.get("back_on"),
            "held": len(mine.get("held", [])), "urgent": mine.get("urgent", 0), "acting": acting,
            "held_preview": [next((ln.strip() for ln in h["text"].splitlines() if ln.strip()), "")[:110]
                             for h in mine.get("held", [])[-6:]]}


def _brief(org, person: str) -> dict | None:
    if org is None or not hasattr(org, "brief_data") or not org.access.can(person, "decisions.founder"):
        return None
    from app.pa.brief import compose
    now = datetime.now(timezone.utc)
    try:
        data = org.brief_data(person, now)
    except Exception as exc:  # the page must still load if one part of the brief breaks
        return {"text": f"The brief could not be put together: {type(exc).__name__}.", "error": True}
    return {"text": compose(data, model_available=data.system_mode == "Full"), "decisions": len(data.decisions),
            "deadlines": data.deadlines, "moved": data.moved, "worry": data.worry, "mode": data.system_mode}


def _team(org, person: str) -> list[dict] | None:
    if org is None or not org.access.can(person, "people.view"):
        return None
    now = datetime.now(timezone.utc)
    people = sorted(set(org.dispatcher.team.values()))
    out = []
    for p in people:              # names and access only: chat ids (phone numbers) never reach the page
        perms = sorted({g.permission for g in org.access.grants if g.person_id == p and g.active(now)})
        out.append({"name": p, "founder": "decisions.founder" in perms, "permissions": perms})
    return out


def _requests(state, person: str) -> list[dict]:
    """Every approval request the person can see: pending, and decided in the last 7 days (newest first)."""
    desk = state.dispatcher.desk
    if desk is None:
        return []
    since = datetime.now(timezone.utc).timestamp() - 7 * 86400
    org = getattr(state, "org", None)
    published = getattr(getattr(org, "publisher", None), "published", None) or {}
    out = []
    for r in sorted(desk.requests.values(), key=lambda r: r.created_at, reverse=True):
        if r.status.value != "pending" and r.created_at.timestamp() < since:
            continue
        out.append({"id": r.id, "kind": r.action.kind, "channel": r.action.channel, "tier": r.action.tier,
                    "status": r.status.value, "needs": r.needs, "drafted_by": r.drafted_by,
                    "decided_by": r.decided_by, "note": r.note, "media": list(r.media),
                    "faces_unchecked": len(desk.unchecked_faces(r)),     # approve with "approve_faces_checked"
                    "created_at": r.created_at.isoformat(), "can_approve": desk.access.can(person, r.needs),
                    # A post that went out: "posted" through the platform, "by_hand" when it became a job for a person.
                    "published": (None if r.id not in published else
                                  "by_hand" if published[r.id] == "manual" else "posted"),
                    "draft": str(r.draft)[:60000 if r.action.kind == "email_batch" else 4000]})
    return out[:80]


def _notices(org, person: str) -> list[dict]:
    """Messages that had no chat to go to, not read yet (newest first)."""
    box = getattr(org, "notices", None) if org is not None else None
    return [{"id": n.id, "text": n.text, "buttons": n.buttons, "at": n.at}
            for n in reversed(box.of(person, unread=True))][:20] if box is not None else []


def _claude(org) -> dict:
    """Whether Claude's work is really being done here, in words."""
    lane = getattr(org, "lane", None) if org is not None else None
    waiting = len(lane.queued()) if lane is not None else 0
    worker = getattr(org, "lane_worker", None) if org is not None else None
    if worker is None or not worker.enabled:
        return {"on": False, "words": f"{waiting} waiting for your Claude Code" if waiting
                else "Off: your Claude Code does it"}
    if worker.clock() < worker.resting_until:
        return {"on": False, "words": f"Resting at the plan's limit, {waiting} waiting"}
    if not worker.claude_ready():
        return {"on": False, "words": f"Not signed in here, {waiting} waiting"}
    return {"on": True, "words": f"{waiting} in the queue" if waiting else "Ready"}


def _lanes(org, person: str) -> list[dict] | None:
    auto = getattr(org, "autonomy", None) if org is not None else None
    if auto is None or not org.access.can(person, "decisions.founder"):
        return None
    from app.workflows.autonomy import LANE_LABEL, THRESHOLD, VETO_HOURS, VETO_LIMIT
    out = []
    for lane, label in LANE_LABEL.items():
        g = auto.grants.get(lane)
        out.append({"id": lane, "label": label, "streak": auto.streak.get(lane, 0), "threshold": THRESHOLD,
                    "standing": g is not None, "granted_at": g.granted_at if g else None,
                    "sent": g.sent if g else 0,
                    "vetoes": list(g.outcomes.values()).count("veto") if g else 0, "veto_limit": VETO_LIMIT,
                    "veto_hours": g.veto_hours if g else VETO_HOURS})
    return out


def picture(state, person: str) -> dict:
    """Everything the command center shows, for one person. Run with the floor."""
    snap = views.snapshot(state, person)
    org = getattr(state, "org", None)
    can = (lambda p: org.access.can(person, p)) if org is not None else (
        lambda p: state.dispatcher.desk is not None and state.dispatcher.desk.access.can(person, p))
    approvals = sorted(snap.pending_approvals, key=lambda a: not a["can_approve"])
    for a in approvals:
        a["draft"] = str(a["draft"])[:60000 if a["kind"] == "email_batch" else 4000]
    live = sum(1 for r in snap.routes if r["available"])
    return {
        "person": person,
        "generated_at": snap.generated_at,
        "version": fingerprint(state),
        "kill_switches": sorted(org.gate.kill_switches) if org is not None and getattr(org, "gate", None) is not None
        else snap.kill_switches,
        "founder": can("decisions.founder"),
        "status": ("paused" if snap.kill_switches or (org is not None and getattr(org, "gate", None) is not None
                                                        and org.gate.kill_switches) else "attention" if snap.health else
                   "basic" if not live else "ok"),
        "stats": {"approvals": sum(1 for a in approvals if a["can_approve"]), "jobs": len(snap.jobs),
                  "leads": sum(snap.leads.values()), "models_live": live, "models": len(snap.routes),
                  "health": len(snap.health or []), "fell_back": snap.queue},
        "approvals": approvals,
        "jobs": snap.jobs,
        "unconfirmed": snap.unconfirmed,
        "leads": _leads(org, person),
        "calls": _calls(org, person),
        "mailbox": [{"title": t, "hint": h, "rows": rows} for t, h, rows in (snap.mailbox or [])] or None,
        "opportunities": snap.opportunities,
        "upcoming": snap.upcoming or [],
        "away": _away(org, person),
        "brief": _brief(org, person),
        "backlog": snap.backlog,
        "pipelines": snap.pipelines,
        "autonomy": snap.autonomy,
        "health": snap.health,
        "routes": snap.routes,
        "events": snap.recent_events,
        "departments": org.department_status(person) if org is not None and hasattr(org, "department_status") else [],
        "work": org.work_view(person) if org is not None and hasattr(org, "work_view") else None,
        "notices": _notices(org, person),
        "chat": org.screen_chat.of(person) if getattr(org, "screen_chat", None) is not None else [],
        "claude": _claude(org),
        "team": _team(org, person),
        "requests": _requests(state, person),
        "lanes": _lanes(org, person),
        "grants": sorted(p for p in _all_permissions() if can(p)),
        "lane_jobs": len(org.lane.queued()) if org is not None and getattr(org, "lane", None) is not None else 0,
    }


def _all_permissions() -> set[str]:
    from app.access.permissions import PERMISSIONS
    return set(PERMISSIONS)
