"""Operations: notices problems and tells the founder in plain words, at most once a day per kind of problem."""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app.workflows.scheduler import Job

IST_OFFSET = timedelta(hours=5, minutes=30)


def health_issues(org, now: datetime) -> dict[str, str]:
    """kind -> plain-language note. Only real, current problems."""
    issues: dict[str, str] = {}
    org._dept_errors = getattr(org, "_dept_errors", {})
    seen = getattr(org, "_ops_seen", {"scheduler": 0, "delivery": 0, "outreach": 0, "media": 0})
    if len(org.scheduler.errors) > seen["scheduler"]:
        last = org.scheduler.errors[-1]
        issues["scheduler"] = f"A scheduled job failed: {last[:160]}"
    if len(org.outbox.messages) >= 10:
        issues["delivery"] = (f"{len(org.outbox.messages)} messages are waiting to be delivered. Is the bot "
                              "token or WhatsApp set up correctly?")
    elif len(org.delivery_errors) > seen["delivery"]:
        issues["delivery"] = f"A message couldn't be delivered: {org.delivery_errors[-1][:160]}"
    trimmed = getattr(org, "outbox_trimmed", 0)
    if trimmed:
        from app.wiring import OUTBOX_SAVED
        issues["outbox_trim"] = (f"{len(org.outbox.messages)} messages are waiting to be delivered, more than the "
                                 f"{OUTBOX_SAVED} kept safe across a restart: the oldest {trimmed} would be "
                                 "lost if the server restarted now. Check the bot token and WhatsApp set-up.")
    out = getattr(org, "outreach", None)
    if out is not None and len(out.errors) > seen["outreach"]:
        issues["outreach"] = f"Outreach had a problem: {out.errors[-1][:160]}"
    media_errors = getattr(org, "media_errors", [])
    if len(media_errors) > seen["media"]:
        issues["media"] = f"Photo processing had a problem: {media_errors[-1][:160]}"
    for name, label in (("pr", "PR"), ("opportunities", "Opportunities"), ("partnerships", "Partnerships"),
                        ("publisher", "Posting"), ("lane_worker", "The department worker"), ("tokens", "Token check")):
        errors = getattr(getattr(org, name, None), "errors", None) or []
        if errors and errors[-1] != org._dept_errors.get(name):
            issues[name] = f"{label} had a problem: {str(errors[-1])[:200]}"
        org._dept_errors[name] = errors[-1] if errors else None
    media = getattr(org, "media", None)
    if media is not None and any(a.kind == "image" for a in media.assets.values()):     # photos are being handled
        from app.media.faces import finder
        name, why = finder()
        if name != "yunet":
            issues["faces"] = ("Photos are searched for faces with the older Haar finder, which misses side-on, small "
                               f"and covered faces ({why[:160]}). Every photo still needs a person's face check "
                               "before posting, but install YuNet so blurring catches more: on the server, run "
                               "python -m app.identity.face_models")
    worker = getattr(org, "lane_worker", None)
    stuck = worker.stuck(now) if worker is not None else []
    if stuck:
        kinds = ", ".join(sorted({j.kind for j in stuck}))
        why = worker.why_not_claude() or "Claude hasn't taken them yet"
        issues["lane_waiting"] = (f"{len(stuck)} job(s) that only Claude can do have waited more than a day "
                                  f"({kinds}). Why: {why}.")
    router = org.router
    if router is not None:
        live = [r for r in router.routes.values() if r.available and not r.paid
                and r.provider not in ("core_cpu", "worker", "claude_lane") and router.health.ok(r.name, now)]
        configured = [r for r in router.routes.values() if r.available and not r.paid
                      and r.provider not in ("core_cpu", "worker", "claude_lane")]
        if configured and not live:
            issues["ai"] = ("Every free AI route is resting or failing right now; replies use templates until "
                            "they recover.")
        from app.router.adapters import OBSERVED_LIMITS
        stray = OBSERVED_LIMITS.get("freellmapi", {}).get("violation")
        if stray:
            issues["pool"] = (f"The FreeLLMAPI pool used {stray}, which is not on the allowed list. "
                              "I've rested the pool; remove that key from it.")
        public_only = OBSERVED_LIMITS.get("freellmapi", {}).get("blocked")
        if public_only:
            issues["pool_list"] = (f"Internal data is kept out of the pool because its list includes {public_only}, "
                                   "which may only see public data. Remove it from the pool and the list.")
        if len(router.queue) >= 25:
            issues["queue"] = f"{len(router.queue)} AI jobs found no free model in the last day and used fallbacks."
    org._ops_seen = {"scheduler": len(org.scheduler.errors), "delivery": len(org.delivery_errors),
                     "outreach": len(out.errors) if out is not None else 0, "media": len(media_errors)}
    return issues


def attach_ops(org) -> None:
    org._ops_notified = {}                     # kind -> local date last told

    def check(now: datetime) -> list[str]:
        today = (now + IST_OFFSET).date().isoformat()
        told = []
        for kind, note in health_issues(org, now).items():
            if org._ops_notified.get(kind) == today:
                continue
            org._ops_notified[kind] = today
            org.tell_founders("System note: " + note)
            told.append(kind)
        if told:
            org.deliver()
        return told

    org.ops_check = check
    org.scheduler.add(Job("ops_check", time(0, 0), check, every=timedelta(minutes=30)))
