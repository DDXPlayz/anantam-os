"""The dashboard. It leads with what the signed-in person must do, step by step; everything else is context.

Actions (approve, done, can't) post back with a per-session token, and go through the same permission checks,
gate and hand-off rules as the chat buttons.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape

from app.core.facts import PROTECTED_KINDS, Status
from app.dashboard.talk_ui import TALK_CSS, TALK_SCRIPT, talk_section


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
                      "media": list(r.media), "faces_unchecked": len(desk.unchecked_faces(r))}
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
            audio_only = r.capabilities == {"transcribe"}
            seen = OBSERVED_LIMITS.get(r.provider + ("-audio" if audio_only else ""), {})
            left = router.quotas.remaining(r, now)
            if "requests_left" in seen:
                left = seen["requests_left"]                     # measured beats configured
            calls, tokens = router.quotas.used_today(r, now)
            routes.append({"name": r.name, "available": r.available and router.health.ok(r.name, now),
                           "left_today": left, "measured": "requests_left" in seen,
                           "used": calls, "tokens_used": tokens, "token_cap": r.daily_tokens,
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
:root{color-scheme:dark;--bg:#050506;--panel:#0c0b0d;--panel2:#121013;--line:#2a1316;--line2:#3d1a1f;
--text:#ece8e8;--muted:#8d8487;--accent:#ff2d42;--accent2:#c8102e;--glow:rgba(255,45,66,.35);
--warn:#f5a524;--warn-bg:#241a06;--ok:#3ddc97;--mono:ui-monospace,"Cascadia Mono","SF Mono",Consolas,monospace}
*{box-sizing:border-box}html{background:var(--bg)}
body{margin:0;color:var(--text);font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
background:radial-gradient(1200px 600px at 50% -10%,rgba(200,16,46,.16),transparent 60%),
linear-gradient(rgba(255,45,66,.035) 1px,transparent 1px) 0 0/100% 32px,var(--bg)}
.hud{font-family:var(--mono);text-transform:uppercase;letter-spacing:.16em;font-size:11px}
header{max-width:1240px;margin:0 auto;padding:16px;display:flex;justify-content:space-between;align-items:center;
gap:12px;flex-wrap:wrap;border-bottom:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:12px}.brand .dot{width:34px;height:34px;border-radius:50%;
border:2px solid var(--accent);box-shadow:0 0 18px var(--glow),inset 0 0 10px var(--glow);
display:grid;place-items:center}.brand .dot i{width:10px;height:10px;border-radius:50%;background:var(--accent);
box-shadow:0 0 12px var(--accent)}
h1{margin:0;font:600 18px/1.1 var(--mono);letter-spacing:.3em;color:#fff}h1 small{display:block;font-size:10px;
letter-spacing:.32em;color:var(--accent);margin-top:4px}
.pill{border:1px solid var(--line2);border-radius:99px;padding:6px 12px;display:inline-flex;gap:8px;align-items:center}
.pill i{width:8px;height:8px;border-radius:50%;background:var(--ok);box-shadow:0 0 8px var(--ok)}
.pill.attn i{background:var(--warn);box-shadow:0 0 8px var(--warn)}.pill.attn{color:var(--warn)}
.clock{font:600 22px var(--mono);color:#fff;letter-spacing:.06em;text-align:right}
.muted{color:var(--muted);font-size:13px}main{max-width:1240px;margin:0 auto;padding:16px 16px 96px}
.hero{display:grid;grid-template-columns:1fr 1.3fr 1fr;gap:14px;margin-bottom:6px}
.core{position:relative;display:grid;place-items:center;min-height:300px;overflow:hidden}
.orb{position:relative;width:230px;height:230px;display:grid;place-items:center}
.orb span{position:absolute;inset:0;border-radius:50%;border:1px solid var(--line2)}
.orb .r1{border:2px solid transparent;border-top-color:var(--accent);border-left-color:var(--accent);
animation:spin 9s linear infinite;box-shadow:0 0 30px var(--glow)}
.orb .r2{inset:22px;border-style:dashed;border-color:rgba(255,45,66,.45);animation:spin 22s linear infinite reverse}
.orb .r3{inset:48px;border:1px solid rgba(255,45,66,.5);box-shadow:inset 0 0 40px var(--glow)}
.orb .r4{inset:84px;background:radial-gradient(circle,#fff 0,var(--accent) 38%,var(--accent2) 60%,transparent 72%);
border:0;box-shadow:0 0 60px var(--accent);animation:pulse 3.2s ease-in-out infinite}
.orb b{position:relative;font:700 15px var(--mono);letter-spacing:.32em;color:#fff;text-shadow:0 0 12px var(--accent);
top:92px}
@keyframes spin{to{transform:rotate(360deg)}}@keyframes pulse{50%{opacity:.72;transform:scale(.94)}}
@media (prefers-reduced-motion:reduce){.orb span{animation:none!important}}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:8px}.stat{border:1px solid var(--line);border-radius:8px;
padding:10px 12px;background:var(--panel2)}.stat b{display:block;font:600 22px var(--mono);color:#fff}
.stat.hot b{color:var(--accent);text-shadow:0 0 10px var(--glow)}
h2{font:600 11px var(--mono);text-transform:uppercase;letter-spacing:.18em;color:var(--accent);
margin:22px 0 10px;display:flex;gap:10px;align-items:center}
h2::before{content:"";width:6px;height:6px;background:var(--accent);box-shadow:0 0 8px var(--accent)}
h2 .n{color:var(--muted);font-weight:400;letter-spacing:.1em;text-transform:none;font-family:inherit}
.card{position:relative;background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);
border-radius:10px;padding:16px;margin:0 0 12px}
.card::before,.card::after{content:"";position:absolute;width:14px;height:14px;border:2px solid var(--accent);
opacity:.75;pointer-events:none}
.card::before{top:-1px;left:-1px;border-right:0;border-bottom:0;border-radius:10px 0 0 0}
.card::after{bottom:-1px;right:-1px;border-left:0;border-top:0;border-radius:0 0 10px 0}
.job{border-color:var(--line2)}.job h3{margin:0 0 4px;font-size:17px;color:#fff}.due{color:var(--warn);font-size:14px}
ol{padding-left:0;list-style:none;margin:12px 0}ol li{display:flex;gap:10px;align-items:flex-start;padding:6px 0}
ol input{width:20px;height:20px;margin-top:2px;accent-color:var(--accent)}
.copy{background:#08070a;border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:8px 0}
.copy b{font-size:12px;color:var(--muted);font-weight:500}.copy pre{white-space:pre-wrap;margin:6px 0 0;
font:14px/1.5 inherit}.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px;align-items:center}
button,.btn{font:inherit;font-size:14px;padding:10px 16px;border-radius:8px;border:1px solid var(--line2);
background:#140d10;color:var(--text);cursor:pointer;text-decoration:none;min-height:44px}
button:hover,.btn:hover{border-color:var(--accent)}
.primary{background:linear-gradient(180deg,var(--accent),var(--accent2));border-color:var(--accent);color:#fff;
box-shadow:0 0 16px var(--glow)}
.small{font-size:12px;padding:4px 10px;min-height:0}input[type=text]{font:inherit;padding:9px 10px;
border:1px solid var(--line2);border-radius:8px;background:#08070a;color:var(--text);flex:1;min-width:200px}
.draft{white-space:pre-wrap;margin:8px 0 0}.tag{font:11px var(--mono);color:var(--accent);border:1px solid var(--line2);
border-radius:99px;padding:1px 8px;margin-right:6px;letter-spacing:.06em}ul{list-style:none;padding:0;margin:0}
ul li{padding:8px 0;border-top:1px solid var(--line)}ul li:first-child{border-top:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}
.empty{color:var(--muted)}.banner{background:var(--warn-bg);color:var(--warn);border-color:var(--warn)}
.health li{color:var(--warn)}details summary{cursor:pointer;padding:6px 0}
.thumbs{display:grid;grid-template-columns:repeat(auto-fill,minmax(96px,1fr));gap:6px;margin:10px 0}
.thumbs img{width:100%;aspect-ratio:1;object-fit:cover;border-radius:6px;border:1px solid var(--line2)}
.dock{position:fixed;left:0;right:0;bottom:0;background:rgba(5,5,6,.92);border-top:1px solid var(--line2);
backdrop-filter:blur(6px);padding:10px 16px}.dock div{max-width:1240px;margin:0 auto;display:flex;
justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:center}
.talk{border:1px solid var(--accent);border-radius:99px;padding:8px 18px;color:#fff;box-shadow:0 0 18px var(--glow)}
.leads .stat{display:inline-block;margin:0 8px 8px 0;min-width:96px}
@media (max-width:880px){.hero{grid-template-columns:1fr}.core{min-height:250px;order:-1}.orb{transform:scale(.85)}
.clock{font-size:18px}}
"""

SCRIPT = """
const clk=document.getElementById('clock');function tick(){if(clk)clk.textContent=new Date().toLocaleTimeString(
 'en-IN',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit',second:'2-digit'})}tick();setInterval(tick,1000);
function bind(root){
root.querySelectorAll('[data-copy]').forEach(b=>b.addEventListener('click',()=>{
 const t=document.getElementById(b.dataset.copy).innerText;navigator.clipboard.writeText(t).then(()=>{
 b.textContent='Copied';setTimeout(()=>b.textContent='Copy',1500)})}));
root.querySelectorAll('form[data-cant]').forEach(f=>f.addEventListener('submit',e=>{
 const i=f.querySelector('input[name=note]');if(!i.value.trim()){e.preventDefault();i.focus();
 i.placeholder='Say in one line what is in the way'}}))}
bind(document);
// Live: when anything changes, fetch the page again and swap the lists in place (the conversation stays).
(()=>{if(!window.EventSource)return;let t=null,held=false;
 const typing=()=>{const a=document.activeElement;return a&&a.tagName==='INPUT'&&a.value&&!a.closest('#talk')};
 async function refresh(){if(typing()){held=true;return}held=false;
  try{const r=await fetch('/dashboard',{cache:'no-store',credentials:'same-origin'});if(!r.ok)return;
   const doc=new DOMParser().parseFromString(await r.text(),'text/html');
   const fresh=doc.querySelector('main'),old=document.querySelector('main'),talk=document.getElementById('talk');
   const slot=fresh&&fresh.querySelector('#talk');if(!fresh||!old)return;
   if(slot&&talk)slot.replaceWith(talk);
   const y=window.scrollY;old.replaceWith(fresh);bind(fresh);window.scrollTo(0,y);
   const h=doc.querySelector('header .pill'),p=document.querySelector('header .pill');
   if(h&&p)p.replaceWith(h)}catch(e){}}
 document.addEventListener('focusout',()=>setTimeout(()=>{if(held)refresh()},50));
 const es=new EventSource('/api/v1/live/events');
 es.addEventListener('changed',()=>{clearTimeout(t);t=setTimeout(refresh,400)})})();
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
    verb, label = ("facesok", "Faces checked, approve") if a.get("faces_unchecked") else ("approve", "Approve")
    note = ('<p class="muted">Face check: look at every photo first. Approve only if no face shows that isn\'t '
            'covered by a signed consent.</p>' if a.get("faces_unchecked") else "")
    buttons = ("" if not a["can_approve"] else
               f'{note}<div class="row">{_form(f"/dashboard/approvals/{aid}/{verb}", csrf, label, "primary")}'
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
              + f' <span class="muted">· {r["used"]} calls today</span>'
              + (f' <span class="muted">· about {r["tokens_used"]:,} of {r["token_cap"]:,} tokens a day (published)'
                 "</span>" if r.get("token_cap") else "")
              + (f' <span class="muted">· {r["left_today"]} requests left ('
                 f'{"measured" if r["measured"] else "published"})</span>' if r["left_today"] is not None else "")
              + (f' <span class="muted">· {r["tokens_left"]:,} tokens left this minute (measured)</span>'
                 if r.get("tokens_left") is not None else "")
              for r in s.routes]
    events = [f'<span class="muted">{escape(e["at"])}</span> {escape(e["type"].replace(".", " ").replace("_", " "))}'
              for e in s.recent_events]
    banner = (f'<div class="card banner">Paused: {escape(", ".join(s.kill_switches))}</div>'
              if s.kill_switches else "")
    issues = len(s.health or [])
    live = sum(1 for r in s.routes if r["available"])
    if issues or s.kill_switches:
        status = f'<span class="pill hud attn"><i></i>Attention · {issues or "paused"}</span>'
    elif not live:
        status = '<span class="pill hud attn"><i></i>Basic mode · no AI keys</span>'
    else:
        status = '<span class="pill hud"><i></i>System status · optimal</span>'
    core = [("Approvals", len(mine), bool(mine)), ("Your jobs", len(s.jobs), bool(s.jobs)),
            ("Leads", sum(s.leads.values()), False),
            ("AI models live", f"{live}/{len(s.routes)}" if s.routes else "0", False),
            ("Health issues", issues, bool(issues))]
    if s.autonomy is not None:                                      # founder only
        core.insert(3, ("On my own", len(s.autonomy), False))
    stats = "".join(f'<div class="stat{" hot" if hot else ""}"><b>{escape(str(v))}</b>'
                    f'<span class="hud muted">{escape(k)}</span></div>' for k, v, hot in core)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#050506">
<title>{escape(pa_name)} · {escape(org)}</title>
<style>{CSS}{TALK_CSS}</style></head><body>
<header><div class="brand"><span class="dot"><i></i></span><h1>{escape(pa_name)}<small>{escape(org)} command
center</small></h1></div>{status}
<a class="btn" href="/api/v1/ui">Open the new command center</a>
<a class="btn" href="/api/v1/mobile/">Open the phone app</a>
<div><div class="clock" id="clock">--:--</div>
<div class="muted">{escape(pa_name)} · {escape(s.person)} · {escape(s.generated_at)}</div></div>
</header><main>{banner}
<section class="hero">
<div><h2>Core overview</h2><div class="card stats">{stats}</div></div>
<div class="card core" aria-hidden="true"><div class="orb"><span class="r1"></span><span class="r2"></span>
<span class="r3"></span><span class="r4"></span><b>{escape(pa_name)}</b></div></div>
<div><h2>Live feed</h2><div class="card">{_list(events[:8], "Nothing yet.")}</div></div>
</section>
{talk_section(pa_name, csrf) if csrf else ""}
<h2>Your jobs <span class="n">{len(s.jobs)}</span></h2>{jobs}
<h2>Waiting for approval <span class="n">{len(mine)}</span></h2>{approvals}
<h2>Numbers to confirm <span class="n">{len(s.unconfirmed)}</span></h2>
<div class="card">{_list(unconfirmed, "Everything recorded has been confirmed.")}</div>
<div class="grid">
<div><h2>Leads <a class="n" href="/dashboard/export/leads.csv">download</a></h2>
<div class="card leads">{leads or '<p class="empty">No leads yet.</p>'}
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
{"" if s.health is None else '<div><h2>Health</h2><div class="card health">'
 + _list([escape(h) for h in s.health], "All good.") + "</div></div>"}
<div><h2>AI models <span class="n">{s.queue} fell back in 24h</span></h2>
<div class="card">{_list(routes, "No models.")}</div></div>
<div><h2>Recent activity</h2><div class="card">{_list(events, "Nothing yet.")}</div></div>
</div></main>
<div class="dock"><div><span class="hud muted">Anantam OS · {escape(s.person)}</span>
<span class="talk hud">Talk to {escape(pa_name)} here, or in Telegram</span></div></div>
<script>{SCRIPT}{TALK_SCRIPT}</script></body></html>"""
