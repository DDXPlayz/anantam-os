"""Demo mode: try the PA and dashboard on your own PC before any accounts exist.

    .venv\\Scripts\\python -m app.demo          then open http://127.0.0.1:8000/demo

A chat page stands in for Telegram (you are the founder); sample data shows every part of the dashboard.
Nothing is sent anywhere: no AI keys are used, posts become guided jobs, email is off. Only on 127.0.0.1.

    .venv\\Scripts\\python -m app.demo --ai   use the AI keys from .env: what you type or say goes to those
                                           providers. Messaging, email and publishing stay off.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

DEMO_CHAT = "telegram:demo-founder"

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>A.R.T.H.U.R. demo</title>
<style>
:root{color-scheme:dark;--bg:#050506;--panel:#0f0c0e;--line:#3d1a1f;--text:#ece8e8;--muted:#8d8487;
--accent:#ff2d42;--accent2:#c8102e;--glow:rgba(255,45,66,.35);--mono:ui-monospace,"Cascadia Mono",Consolas,monospace}
*{box-sizing:border-box}html{background:var(--bg)}body{margin:0;color:var(--text);
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
background:radial-gradient(900px 500px at 50% -10%,rgba(200,16,46,.18),transparent 60%),var(--bg)}
main{max-width:720px;margin:0 auto;padding:16px;display:flex;flex-direction:column;min-height:100vh}
header{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;
border-bottom:1px solid var(--line);padding-bottom:12px}
h1{font:600 16px var(--mono);letter-spacing:.3em;margin:8px 0;color:#fff}a{color:var(--accent)}
.muted{color:var(--muted);font-size:13px;font-family:var(--mono);letter-spacing:.06em}
.core{display:grid;place-items:center;padding:18px 0 6px}.orb{position:relative;width:120px;height:120px}
.orb span{position:absolute;inset:0;border-radius:50%}.orb .r1{border:2px solid transparent;
border-top-color:var(--accent);border-left-color:var(--accent);animation:spin 8s linear infinite;
box-shadow:0 0 24px var(--glow)}.orb .r2{inset:16px;border:1px dashed rgba(255,45,66,.5);
animation:spin 18s linear infinite reverse}.orb .r3{inset:38px;background:radial-gradient(circle,#fff 0,
var(--accent) 40%,var(--accent2) 62%,transparent 74%);box-shadow:0 0 40px var(--accent);
animation:pulse 3s ease-in-out infinite}
@keyframes spin{to{transform:rotate(360deg)}}@keyframes pulse{50%{opacity:.7;transform:scale(.93)}}
@media (prefers-reduced-motion:reduce){.orb span{animation:none}}
.state{font:11px var(--mono);letter-spacing:.24em;color:var(--accent);margin-top:10px}
#log{flex:1;display:flex;flex-direction:column;gap:8px;padding:12px 0}
.msg{max-width:85%;padding:10px 12px;border-radius:10px;white-space:pre-wrap;border:1px solid var(--line)}
.me{align-self:flex-end;background:linear-gradient(180deg,var(--accent),var(--accent2));color:#fff;
border-color:var(--accent)}
.pa{align-self:flex-start;background:var(--panel);border-left:2px solid var(--accent)}
.btns{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
button{font:inherit;padding:8px 12px;border-radius:8px;border:1px solid var(--line);background:#140d10;
color:var(--text);cursor:pointer;min-height:40px}button:hover{border-color:var(--accent)}
form{display:flex;gap:8px;position:sticky;bottom:0;background:var(--bg);padding:8px 0}
input{flex:1;font:inherit;padding:10px;border-radius:8px;border:1px solid var(--line);background:#08070a;
color:var(--text)}input:focus{outline:1px solid var(--accent)}
form button[type=submit]{border-color:var(--accent);box-shadow:0 0 14px var(--glow);color:#fff}
.hint{display:flex;gap:6px;flex-wrap:wrap}.hint button{font-size:13px;min-height:32px;padding:4px 10px;
font-family:var(--mono)}
</style></head><body><main>
<header><h1>A.R.T.H.U.R. (demo)</h1><span class="muted">You are the founder ·
<a href="/demo/dashboard">open the dashboard</a></span></header>
<div class="core" aria-hidden="true"><div class="orb"><span class="r1"></span><span class="r2"></span>
<span class="r3"></span></div><div class="state">Standing by</div></div>
<div class="hint" id="hints"></div>
<div id="log"></div>
<form id="f"><input id="t" autocomplete="off" placeholder="Talk to Arthur" aria-label="Message">
<button type="submit">Send</button></form></main>
<script>
const log=document.getElementById('log');
const tries=["help","session done, about 30 kids, wind tunnel test","yes","status","jobs",
 "decided: we post every day at 6:30 pm","notes: grid looks messy; pitch two CSR teams",
 "research CSR rules for schools"];
for(const h of tries){const b=document.createElement('button');b.type='button';b.textContent=h;
 b.onclick=()=>say(h);document.getElementById('hints').appendChild(b);}
function add(text,who,buttons){const d=document.createElement('div');d.className='msg '+who;d.textContent=text;
 if(buttons&&buttons.length){const r=document.createElement('div');r.className='btns';
  for(const [id,title] of buttons){const b=document.createElement('button');b.type='button';b.textContent=title;
   b.onclick=()=>say(null,id,title);r.appendChild(b);}d.appendChild(r);}
 log.appendChild(d);window.scrollTo(0,document.body.scrollHeight);}
async function say(text,button,title){add(text||('['+title+']'),'me');
 const r=await fetch('/demo/say',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({text:text||'',button:button||null})});
 const j=await r.json();for(const m of j.messages){add(m.text,'pa',m.buttons);}}
document.getElementById('f').onsubmit=e=>{e.preventDefault();const t=document.getElementById('t');
 if(t.value.trim()){say(t.value.trim());t.value='';}};
add("Hi! I'm A.R.T.H.U.R., Anantam's assistant (demo). Tap a suggestion or just talk to me. 'help' lists it all.",
 'pa');
</script></body></html>"""


def seed(org) -> None:
    """Sample data so every part of the dashboard has something in it. All clearly fictional."""
    from app.channels.model import InboundMessage
    from app.departments.outreach import Stage
    d = org.dispatcher
    now = datetime.now(timezone.utc)
    d.handle(InboundMessage("telegram", "demo-founder", text="programme: Hands-on racing-car engineering for "
                            "grades 6-10 in NGO schools: students design, build and test balsa racers over 6 weeks."))
    d.handle(InboundMessage("telegram", "demo-founder", text="yes"))
    d.handle(InboundMessage("telegram", "demo-founder", text="session done, 24 students, first wind tunnel test"))
    d.handle(InboundMessage("telegram", "demo-founder", text="yes"))
    lead, _ = org.outreach.add_lead("Example Foundation", "csr@example.org", "csr",
                                    "Funds STEM labs in Delhi government schools (sample)", "demo",
                                    contact_name="Sample Contact")
    if lead is not None:
        lead.stage = Stage.CONTACTED
        lead.next_on = (now + timedelta(days=3)).date()
    org.opportunities.add({"name": "Sample Youth STEM Award (demo)", "url": "https://example.org/award",
                           "deadline": (now + timedelta(days=20)).date().isoformat(), "kind": "award",
                           "eligibility": "Youth-led groups (sample)", "why": "Recognises youth-led STEM access",
                           "fit": 8}, "demo", now.date())
    for o in list(org.opportunities.items.values()):
        org.opportunities.suggest(o)
    from app.departments.growth import Mandate
    org.propose_mandate(Mandate("sponsorship", "csr", "5 conversations with CSR teams that fund education", 100,
                                "Anantam has no sponsorship pipeline yet. Cold outreach needs hundreds of contacts "
                                "for a handful of warm conversations, so it should start now and ramp up safely."))
    org.outbox.messages.clear()


AI_SETTINGS = ("GROQ_API_KEY", "GEMINI_API_KEY", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
               "OPENROUTER_API_KEY", "CEREBRAS_API_KEY", "MISTRAL_API_KEY", "FREELLMAPI_URL", "FREELLMAPI_KEY",
               "FREELLMAPI_PROVIDERS", "CORE_CPU_URL", "WORKER_URL")


def ai_keys(path: str | None = None) -> dict[str, str]:
    """Only the AI settings from the secret file: never bots, mailboxes or publishing tokens."""
    from app.envfile import load_env_file
    found: dict[str, str] = {}
    load_env_file(path, found)
    return {k: v for k, v in found.items() if k in AI_SETTINGS and v}


def build_demo(ai: dict[str, str] | None = None):
    from app.api.main import AppState, Secrets, create_app
    from app.config import Settings
    from app.dashboard.auth import DashboardAuth
    from app.wiring import build_org
    data = tempfile.mkdtemp(prefix="anantam-demo-")
    env = {"TEAM_IDS": f"{DEMO_CHAT}=founder", "TEAM_ROLES": "founder=founder", "AOS_NO_ROUTER": "1",
           "AOS_DB_PATH": os.path.join(data, "demo.db"), "BRAND_COVERS": "1", "LIVE_LOOKUPS": "1" if ai else "0"}
    router = None
    if ai:                                       # real free models; everything else stays off
        from app.router.adapters import build_router
        router = build_router(Settings(), env=ai, claude_lane_active=False)
    org = build_org(Settings(), env=env, router=router, senders={})
    seed(org)
    auth = DashboardAuth("demo-only-secret")
    state = AppState(Secrets(None, None, None), org.dispatcher, outbox=org.outbox, org=org, auth=auth,
                     router=org.router,
                     base_url="http://127.0.0.1:8000")
    app = create_app(state)
    add_demo_routes(app, state, org)
    return app, state, org


def add_demo_routes(app, state, org) -> None:
    from app.channels.model import InboundMessage
    from app.dashboard.auth import COOKIE

    def local_only(request: Request) -> None:
        if request.client is None or request.client.host not in ("127.0.0.1", "::1", "testclient"):
            raise HTTPException(status_code=404)

    @app.get("/demo", response_class=HTMLResponse)
    def demo_page(request: Request) -> HTMLResponse:
        local_only(request)
        return HTMLResponse(PAGE)

    @app.post("/demo/say")
    async def demo_say(request: Request) -> dict:
        local_only(request)
        body = await request.json()

        def run():
            msg = InboundMessage("telegram", "demo-founder", text=str(body.get("text") or "")[:4000],
                                 button_reply=body.get("button") or None)
            before = len(org.outbox.messages)
            reply = org.dispatcher.handle(msg)
            if reply:
                m = org.outbox.send("telegram", "demo-founder", reply)
                org.outbox.messages.remove(m)
                org.outbox.messages.insert(before, m)
            mine = [m for m in org.outbox.messages if m.to == "demo-founder"]
            org.outbox.messages = [m for m in org.outbox.messages if m.to != "demo-founder"]
            org.save_state()
            return [{"text": m.text, "buttons": [[b.id, b.title] for b in m.buttons]} for m in mine]
        return {"messages": await state.run(run)}

    @app.get("/demo/dashboard")
    def demo_dashboard(request: Request) -> RedirectResponse:
        local_only(request)
        r = RedirectResponse("/dashboard", status_code=303)
        r.set_cookie(COOKIE, state.auth.make_session("founder"), httponly=True, samesite="lax")
        return r


def main() -> None:
    import uvicorn
    ai = ai_keys() if "--ai" in sys.argv else None
    app, _, _ = build_demo(ai)
    sends = "what you type or say goes to your AI providers" if ai else "nothing is sent anywhere"
    print(f"Demo running: open http://127.0.0.1:8000/demo/dashboard  (Ctrl+C to stop; {sends})")
    # --tailnet: reached through `tailscale serve` on this PC. The server still listens on 127.0.0.1 only; the
    # forwarded address is ignored so the demo pages accept it. Anyone allowed on the tailnet can then use them.
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("AOS_PORT", "8000")),
                proxy_headers="--tailnet" not in sys.argv)


if __name__ == "__main__":
    main()
