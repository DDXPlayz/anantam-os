"""The dashboard. It leads with what the signed-in person must do, step by step; everything else is context.

Actions (approve, done, can't) post back with a per-session token, and go through the same permission checks,
gate and hand-off rules as the chat buttons.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape

from app.core.facts import PROTECTED_KINDS, Status


@dataclass
class Snapshot:
    person: str
    jobs: list[dict]
    pending_approvals: list[dict]
    unconfirmed: list[dict]
    leads: dict[str, int]
    opportunities: list[dict]
    routes: list[dict]
    queue: int
    recent_events: list[dict]
    kill_switches: list[str]
    generated_at: str
    upcoming: list[str] | None = None
    backlog: list[str] | None = None
    pipelines: list[str] | None = None
    lead_rows: list[str] | None = None
    autonomy: list[str] | None = None          # what A.R.T.H.U.R. does on its own (founder only)
    health: list[str] | None = None            # open problems from the self-check
    mailbox: list[tuple[str, str, list[str]]] | None = None   # (title, hint, rows) per mailbox section


def snapshot(state, person: str) -> Snapshot:
    d = state.dispatcher
    desk = d.desk
    org = getattr(state, "org", None)
    approvals = []
    if desk is not None:
        approvals = [{"id": r.id, "kind": r.action.kind, "channel": r.action.channel, "tier": r.action.tier,
                      "draft": r.draft, "needs": r.needs, "can_approve": desk.access.can(person, r.needs),
                      "media": list(r.media)}
                     for r in desk.pending()]
    jobs = []
    if org is not None and org.handoffs is not None:
        jobs = [{"id": h.id, "title": h.title, "why": h.why, "steps": h.steps, "copy": h.copy, "link": h.link,
                 "due": h.due.strftime("%a %d %b") if h.due else None, "claimed": h.owner == person}
                for h in org.handoffs.for_person(person)]
    leads: dict[str, int] = {}
    opportunities: list[dict] = []
    lead_rows: list[str] = []
    if org is not None and org.outreach is not None and (
            org.access.can(person, "leads.view") or org.access.can(person, "outreach.view")):
        leads = {k: v for k, v in org.outreach.pipeline_counts().items() if v}
        active = [lead for lead in org.outreach.leads.values()
                  if lead.stage.value in ("queued", "contacted", "replied", "with_human")]
        active.sort(key=lambda lead: (lead.stage.value != "replied", str(lead.next_on or "")))
        lead_rows = [f"{lead.org} · {lead.stage.value.replace('_', ' ')}"
                     + (f" · next {lead.next_on:%d %b}" if lead.next_on else "")
                     + (f" · {lead.owner}" if lead.owner else "") for lead in active[:10]]
    mailbox = None
    if lead_rows is not None and org is not None and hasattr(org, "mailbox_view") and (
            org.access.can(person, "leads.view") or org.access.can(person, "outreach.view")):
        from app.departments.mailbox import SECTIONS
        view = org.mailbox_view()
        mailbox = [(title, hint, [f"[{r['department']}] {r['org']} · {r['stage'].replace('_', ' ')}"
                                  + (f" · {r['owner']}" if r["owner"] else "")
                                  + (f" · {r['note']}" if r["note"] else "")
                                  for r in view.sections[key][:40]])
                   for key, title, hint in SECTIONS]
    if org is not None and org.opportunities is not None and org.access.can(person, "opportunities.view"):
        opportunities = [{"name": o.name, "status": o.status.value, "kind": o.kind, "url": o.url,
                          "deadline": o.deadline.strftime("%d %b") if o.deadline else "open"}
                         for o in sorted(org.opportunities.items.values(), key=lambda o: str(o.deadline))
                         if o.status.value not in ("skipped", "expired")][:12]
    current = [f for f in d.facts.all() if d.facts.is_current(f.id)]
    unconfirmed = [{"kind": f.kind, "value": f.value, "subject": f.subject, "approximate": f.approximate}
                   for f in current if f.status is Status.ASSERTED and f.kind in PROTECTED_KINDS]
    routes, queue = [], 0
    router = getattr(state, "router", None)
    if router is not None:
        now = router.clock()
        from app.router.adapters import OBSERVED_LIMITS
        routes = []
        for r in router.routes.values():
            if r.paid:
                continue
            seen = OBSERVED_LIMITS.get(r.provider, {})
            left = router.quotas.remaining(r, now)
            if "requests_left" in seen:
                left = seen["requests_left"]                     # measured beats configured
            routes.append({"name": r.name, "available": r.available and router.health.ok(r.name, now),
                           "left_today": left,
                           "tokens_left": seen.get("tokens_left")})
        queue = len(router.queue)
    events = [{"type": e.type, "at": e.occurred_at.strftime("%d %b %H:%M")} for e in d.events.all()[-12:]][::-1]
    upcoming = [f"{a.on:%a %d %b}: {a.description[:80]}" for a in sorted(d.activities, key=lambda a: a.on)
                if a.status.value in ("expected", "postponed")][:8]
    backlog = pipelines = None
    if org is not None and org.access.can(person, "decisions.founder"):
        if hasattr(org, "open_backlog"):
            backlog = [f"[{b.department}] {b.text}" for b in org.open_backlog()][:12]
        dev = getattr(org, "developer", None)
        if dev is not None:
            pipelines = [f"{c.name} ({c.department}): {c.status}" for c in dev.cards.values()]
    autonomy = health = None
    if org is not None and org.access.can(person, "decisions.founder"):
        auto = getattr(org, "autonomy", None)
        if auto is not None:
            autonomy = [line[2:] for line in auto.summary().splitlines() if line.startswith("- ")]
        dog = getattr(org, "watchdog", None)
        if dog is not None:
            health = [f"{i.text} Fix: {i.fix}" for i in dog.known.values()]
    return Snapshot(person, jobs, approvals, unconfirmed, leads, opportunities, routes, queue, events,
                    sorted(getattr(state, "kill_switches", set())),
                    datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC"), upcoming, backlog, pipelines,
                    lead_rows, autonomy, health, mailbox)


CSS = """
:root{--bg:#f6f5f1;--panel:#fff;--line:#e4e1d8;--text:#1f1e1b;--muted:#6b685f;--accent:#0f6e56;--accent-bg:#e1f5ee;
--warn:#854f0b;--warn-bg:#faeeda}
@media (prefers-color-scheme:dark){:root{--bg:#141412;--panel:#1d1c1a;--line:#2e2d29;--text:#ecebe6;--muted:#9c9a92;
--accent:#5dcaa5;--accent-bg:#0b2b22;--warn:#efb04a;--warn-bg:#2d2008}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{max-width:860px;margin:0 auto;padding:24px 16px 8px;display:flex;justify-content:space-between;
align-items:baseline;gap:12px;flex-wrap:wrap}h1{margin:0;font-size:20px;font-weight:600}
.muted{color:var(--muted);font-size:14px}main{max-width:860px;margin:0 auto;padding:8px 16px 48px}
h2{font-size:15px;font-weight:600;margin:28px 0 10px}h2 .n{color:var(--muted);font-weight:400}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;margin:0 0 12px}
.job{border-color:var(--accent)}.job h3{margin:0 0 4px;font-size:17px}.due{color:var(--warn);font-size:14px}
ol{padding-left:0;list-style:none;margin:12px 0}ol li{display:flex;gap:10px;align-items:flex-start;padding:6px 0}
ol input{width:20px;height:20px;margin-top:2px;accent-color:var(--accent)}
.copy{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:8px 0}
.copy b{font-size:13px;color:var(--muted);font-weight:500}.copy pre{white-space:pre-wrap;margin:6px 0 0;
font:14px/1.5 inherit}.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
button,.btn{font:inherit;font-size:15px;padding:10px 16px;border-radius:8px;border:1px solid var(--line);
background:var(--panel);color:var(--text);cursor:pointer;text-decoration:none;min-height:44px}
.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.small{font-size:13px;padding:4px 10px;min-height:0}input[type=text]{font:inherit;padding:9px 10px;
border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--text);flex:1;min-width:200px}
.draft{white-space:pre-wrap;margin:8px 0 0}.tag{font-size:12px;color:var(--muted);border:1px solid var(--line);
border-radius:99px;padding:1px 8px;margin-right:6px}ul{list-style:none;padding:0;margin:0}
ul li{padding:7px 0;border-top:1px solid var(--line)}ul li:first-child{border-top:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.empty{color:var(--muted)}.banner{background:var(--warn-bg);color:var(--warn);border-color:var(--warn)}
.stat{display:inline-block;margin:0 14px 6px 0}.stat b{font-size:20px;display:block}
.thumbs{display:grid;grid-template-columns:repeat(auto-fill,minmax(96px,1fr));gap:6px;margin:10px 0}
.thumbs img{width:100%;aspect-ratio:1;object-fit:cover;border-radius:6px;border:1px solid var(--line)}
"""

SCRIPT = """
document.querySelectorAll('[data-copy]').forEach(b=>b.addEventListener('click',()=>{
 const t=document.getElementById(b.dataset.copy).innerText;navigator.clipboard.writeText(t).then(()=>{
 b.textContent='Copied';setTimeout(()=>b.textContent='Copy',1500)})}));
document.querySelectorAll('form[data-cant]').forEach(f=>f.addEventListener('submit',e=>{
 const i=f.querySelector('input[name=note]');if(!i.value.trim()){e.preventDefault();i.focus();
 i.placeholder='Say in one line what is in the way'}}));
"""


def _form(action: str, csrf: str, label: str, cls: str = "") -> str:
    return (f'<form method="post" action="{escape(action)}" style="display:inline">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            f'<button class="{cls}" type="submit">{escape(label)}</button></form>')


def _job(j: dict, csrf: str) -> str:
    steps = "".join(f'<li><input type="checkbox" aria-label="step {i}"><span>{escape(s)}</span></li>'
                    for i, s in enumerate(j["steps"], 1))
    copies = "".join(
        f'<div class="copy"><b>{escape(label)}</b> <button class="small" data-copy="c-{j["id"]}-{n}" type="button">'
        f'Copy</button><pre id="c-{j["id"]}-{n}">{escape(text)}</pre></div>'
        for n, (label, text) in enumerate(j["copy"]))
    safe_link = j["link"] if j["link"] and str(j["link"]).startswith(("https://", "http://")) else None
    link = (f'<a class="btn" href="{escape(safe_link)}" target="_blank" rel="noopener noreferrer">Open the link</a>'
            if safe_link else "")
    jid = j["id"]
    claim = "" if j["claimed"] else _form(f"/dashboard/jobs/{jid}/claim", csrf, "I'll do it")
    due = f'<div class="due">By {escape(j["due"])}</div>' if j["due"] else ""
    return (f'<div class="card job"><h3>{escape(j["title"])}</h3><div class="muted">{escape(j["why"])}</div>{due}'
            f'<ol>{steps}</ol>{copies}<div class="row">{link}{claim}'
            f'{_form(f"/dashboard/jobs/{jid}/done", csrf, "Done", "primary")}</div>'
            f'<form class="row" method="post" action="/dashboard/jobs/{escape(jid)}/cant" data-cant>'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            f'<input type="text" name="note" maxlength="300" placeholder="Stuck? Say what is in the way">'
            f'<button type="submit">Can\'t do it</button></form></div>')


def _approval(a: dict, csrf: str) -> str:
    aid = a["id"]
    buttons = ("" if not a["can_approve"] else
               f'<div class="row">{_form(f"/dashboard/approvals/{aid}/approve", csrf, "Approve", "primary")}'
               f'{_form(f"/dashboard/approvals/{aid}/reject", csrf, "Reject")}'
               f'<span class="muted">To ask for changes, use the Change button in chat.</span></div>')
    who = "" if a["can_approve"] else '<span class="tag">waiting for someone else</span>'
    thumbs = "".join(f'<img src="/dashboard/media/{escape(m)}" alt="photo {i}" loading="lazy">'
                     for i, m in enumerate(a.get("media", []), 1))
    thumbs = f'<div class="thumbs">{thumbs}</div>' if thumbs else ""
    limit = 60000 if a["kind"] == "email_batch" else 1200          # a batch shows every email in full
    return (f'<div class="card"><span class="tag">{escape(a["kind"])} · {escape(a["channel"])}</span>{who}'
            f'{thumbs}<div class="draft">{escape(str(a["draft"])[:limit])}</div>{buttons}</div>')


def _list(items: list[str], empty: str) -> str:
    if not items:
        return f'<p class="empty">{escape(empty)}</p>'
    return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def render(s: Snapshot, org: str, pa_name: str, csrf: str = "") -> str:
    jobs = "".join(_job(j, csrf) for j in s.jobs) or \
        '<p class="empty">Nothing for you to do right now. New jobs also arrive in chat.</p>'
    mine = [a for a in s.pending_approvals if a["can_approve"]]
    others = [a for a in s.pending_approvals if not a["can_approve"]]
    approvals = "".join(_approval(a, csrf) for a in mine + others) or '<p class="empty">Nothing waiting.</p>'
    unconfirmed = [f'<span class="tag">{escape(u["kind"].replace("_", " "))}</span>'
                   f'{"about " if u["approximate"] else ""}{escape(str(u["value"])[:200])}'
                   ' <span class="muted">(reply in chat to confirm)</span>' for u in s.unconfirmed]
    leads = "".join(f'<span class="stat"><b>{v}</b><span class="muted">{escape(k.replace("_", " "))}</span></span>'
                    for k, v in s.leads.items())
    opps = [f'<span class="tag">{escape(o["status"].replace("_", " "))}</span>{escape(o["name"])} '
            f'<span class="muted">· {escape(o["kind"])} · {escape(o["deadline"])}</span>' for o in s.opportunities]
    routes = [f'{"●" if r["available"] else "○"} {escape(r["name"])}'
              + (f' <span class="muted">· {r["left_today"]} left today</span>' if r["left_today"] is not None else "")
              + (f' <span class="muted">· {r["tokens_left"]:,} tokens left</span>' if r.get("tokens_left") else "")
              for r in s.routes]
    events = [f'<span class="muted">{escape(e["at"])}</span> {escape(e["type"])}' for e in s.recent_events]
    banner = (f'<div class="card banner">Paused: {escape(", ".join(s.kill_switches))}</div>'
              if s.kill_switches else "")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(org)} OS</title>
<style>{CSS}</style></head><body>
<header><h1>{escape(org)}</h1><div class="muted">{escape(pa_name)} · {escape(s.person)} · {escape(s.generated_at)}</div>
</header><main>{banner}
<h2>Your jobs <span class="n">{len(s.jobs)}</span></h2>{jobs}
<h2>Waiting for approval <span class="n">{len(mine)}</span></h2>{approvals}
<h2>Numbers to confirm <span class="n">{len(s.unconfirmed)}</span></h2>
<div class="card">{_list(unconfirmed, "Everything recorded has been confirmed.")}</div>
<div class="grid">
<div><h2>Leads <a class="n" href="/dashboard/export/leads.csv">download</a></h2>
<div class="card">{leads or '<p class="empty">No leads yet.</p>'}
{_list([escape(r) for r in (s.lead_rows or [])], "") if s.lead_rows else ""}</div></div>
{"" if not s.mailbox else '<div><h2>Mailbox</h2><div class="card">' + "".join(
    f'<details><summary>{escape(t)} <span class="n">{len(rows)}</span></summary><p class="muted">{escape(h)}</p>'
    + _list([escape(r) for r in rows], "None.") + "</details>" for t, h, rows in s.mailbox) + "</div></div>"}
<div><h2>Opportunities <a class="n" href="/dashboard/export/opportunities.csv">download</a></h2>
<div class="card">{_list(opps, "None found yet.")}</div></div>
</div>
<div class="grid">
<div><h2>Upcoming sessions <span class="n">you told me</span></h2>
<div class="card">{_list([escape(u) for u in (s.upcoming or [])], "None noted.")}</div></div>
{"" if s.backlog is None else '<div><h2>Department lists</h2><div class="card">'
 + _list([escape(b) for b in s.backlog], "Nothing open.") + "</div></div>"}
{"" if s.pipelines is None else '<div><h2>Pipelines</h2><div class="card">'
 + _list([escape(p) for p in s.pipelines], "None yet.") + "</div></div>"}
{"" if s.autonomy is None else '<div><h2>On my own <span class="n">say manual to take back</span></h2>'
 + '<div class="card">' + _list([escape(a) for a in s.autonomy], "Nothing yet: everything comes to you first.")
 + "</div></div>"}
{"" if s.health is None else '<div><h2>Health</h2><div class="card">'
 + _list([escape(h) for h in s.health], "All good.") + "</div></div>"}
</div>
<div class="grid">
<div><h2>AI models <span class="n">{s.queue} queued</span></h2>
<div class="card">{_list(routes, "No models.")}</div></div>
<div><h2>Recent activity</h2><div class="card">{_list(events, "Nothing yet.")}</div></div>
</div></main><script>{SCRIPT}</script></body></html>"""
