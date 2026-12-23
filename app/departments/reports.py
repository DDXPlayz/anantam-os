"""Weekly report for the founder (email and chat). Built from records by code: every number is counted, not
written by a model."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from app.core.facts import Status


def weekly_digest(org, now: datetime) -> tuple[str, str]:
    since = now - timedelta(days=7)
    lines: list[str] = []

    counts = [f for f in org.facts.all() if f.kind == "participant_count" and f.status is Status.VERIFIED
              and org.facts.is_current(f.id) and f.recorded_at >= since]
    lines.append("Programmes (recorded from your reports)")
    lines.append(f"- {len(counts)} session(s) confirmed, {sum(int(f.value) for f in counts)} students"
                 if counts else "- No sessions confirmed this week")

    reqs = [r for r in org.desk.requests.values() if r.created_at >= since]
    posts = [r for r in reqs if r.action.kind == "post"]
    approved = [r for r in posts if r.status.value == "approved"]
    published = getattr(getattr(org, "publisher", None), "published", {})
    auto = sum(1 for r in approved if published.get(r.id, "manual") != "manual")
    lines += ["", "Social media",
              f"- {len(posts)} draft(s), {len(approved)} approved ({auto} posted automatically, "
              f"{len(approved) - auto} posted by hand)"]
    report = getattr(org, "latest_social_report", None)
    if report:
        lines += [f"  {ln}" for ln in report.splitlines()[1:4]]

    dept = getattr(org, "partnerships", None)
    if dept is not None and dept.partners:
        quiet = dept.quiet(now.date())
        lines += ["", "Partners", f"- {len(dept.active())} active"
                  + (f"; not contacted for a month: {', '.join(p.org for p in quiet[:5])}" if quiet else "")]

    out = getattr(org, "outreach", None)
    if out is not None:
        c = {k: v for k, v in out.pipeline_counts().items() if v}
        sent = sum(1 for lead in out.leads.values() for t in lead.touches
                   if t["kind"] in ("email", "follow_up") and t["on"] >= since.date().isoformat())
        replies = sum(1 for lead in out.leads.values() for t in lead.touches
                      if t["kind"] == "reply" and t["on"] >= since.date().isoformat())
        lines += ["", "Leads", f"- {sent} email(s) sent, {replies} repl(y/ies) this week",
                  "- Pipeline: " + (", ".join(f"{k.replace('_', ' ')} {v}" for k, v in c.items()) or "empty")]

    mandates = [m for m in getattr(org, "mandates", {}).values() if m.status in ("active", "paused")]
    if mandates:
        lines += ["", "Growth mandates (standing approvals)"]
        for m in mandates:
            f = org.mandate_funnel(m)
            lines.append(f"- {m.department} → {m.audience} ({m.status}, up to {m.daily}/day): {f['leads']} leads, "
                         f"{f['sent']} emails, {f['replied']} replies, {f['meetings']} meetings, {f['won']} won")

    opp = getattr(org, "opportunities", None)
    if opp is not None:
        st = Counter(o.status.value for o in opp.items.values())
        soon = sorted((o for o in opp.items.values() if o.deadline and o.status.value in
                       ("suggested", "preparing", "with_person") and o.deadline <= (now + timedelta(days=21)).date()),
                      key=lambda o: o.deadline)
        lines += ["", "Opportunities", "- " + (", ".join(f"{k.replace('_', ' ')} {v}" for k, v in st.items())
                                               or "none yet")]
        lines += [f"- Due soon: {o.name} ({o.deadline:%d %b})" for o in soon[:4]]

    hd = getattr(org, "handoffs", None)
    if hd is not None:
        done = [h for h in hd.items.values() if h.status.value == "done" and h.created_at >= since]
        open_ = hd.active()
        lines += ["", "Team jobs", f"- {len(done)} done this week, {len(open_)} open"]
        lines += [f"- Open: {h.title}" + (f" (by {h.due:%d %b})" if h.due else "") for h in open_[:5]]

    if org.router is not None:
        used = Counter(e["route"] for e in org.router.log if e["at"] >= since.isoformat())
        lines += ["", "AI used this week (all free)",
                  "- " + (", ".join(f"{k} {v}" for k, v in used.most_common()) or "none"),
                  f"- {len(org.router.queue)} job(s) in the last day found no free model and used a fallback"]
    lane = getattr(org, "lane", None)
    if lane is not None:
        waiting = len(lane.queued())
        if waiting:
            lines.append(f"- {waiting} job(s) waiting for your Claude lane (run it on your PC)")

    subject = f"{org.settings.org_name} weekly report: week ending {now:%d %b %Y}"
    return subject, "\n".join(lines)
