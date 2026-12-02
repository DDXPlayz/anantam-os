"""The conversation panel's markup, style and script. All text is inserted with textContent, never as HTML."""
from __future__ import annotations

import json
from html import escape

from app.pa.wake import ALIASES, spoken_name

TALK_CSS = """
.talkbox{display:grid;grid-template-columns:1.3fr 1fr;gap:16px;margin:8px 0 24px}
#talk-log{height:300px;overflow-y:auto;display:flex;flex-direction:column;gap:8px;margin-bottom:10px}
.say{max-width:88%;padding:8px 11px;border-radius:10px;white-space:pre-wrap;overflow-wrap:anywhere;
border:1px solid var(--line2)}
.say.me{align-self:flex-end;border-color:var(--accent)}.say.pa{align-self:flex-start;background:var(--panel2);
border-left:2px solid var(--accent)}
.talkrow{display:flex;gap:8px;flex-wrap:wrap}.talkrow input{flex:1;min-width:140px}
.talkrow button[aria-pressed=true]{border-color:var(--accent);box-shadow:0 0 14px var(--glow)}
#talk-panel{max-height:400px;overflow-y:auto;overflow-x:hidden}
#talk-panel .item{border-bottom:1px solid var(--line);padding:8px 0;white-space:pre-wrap;overflow-wrap:anywhere}
#talk-panel .item.current{border-left:2px solid var(--accent);padding-left:8px}
@media (max-width:880px){.talkbox{grid-template-columns:1fr}}
"""


def talk_section(pa_name: str, csrf: str) -> str:
    name = spoken_name(pa_name)
    wake = json.dumps([name.lower(), *ALIASES])
    return f"""<section class="talkbox" id="talk" data-csrf="{escape(csrf)}" data-wake="{escape(wake)}">
<div><h2>Talk to {escape(name)} <span class="n" id="talk-state" role="status">microphone off</span></h2>
<div class="card"><div id="talk-log" aria-live="polite"></div>
<div class="talkrow" id="talk-choices"></div>
<form class="talkrow" id="talk-form"><input type="text" id="talk-input" maxlength="2000" autocomplete="off"
placeholder="Type, or use the microphone" aria-label="Message">
<button type="submit" class="primary">Send</button>
<button type="button" id="talk-record" aria-pressed="false">Record a message</button>
<button type="button" id="talk-listen" aria-pressed="false">Hands-free</button></form>
<p class="muted">Hands-free listens for “{escape(name)}” using your browser's speech service, which may send
the audio to the browser's maker (Google in Chrome). For anything private, use “Record a message”.</p></div></div>
<div><h2 id="talk-title">Side panel</h2><div class="card"><div id="talk-panel">
<p class="empty">Say “what's my review?” or ask about leads, mail or to-dos.</p></div></div></div>
</section>"""


TALK_SCRIPT = """
(()=>{const box=document.getElementById('talk');if(!box)return;
const $=id=>document.getElementById(id),csrf=box.dataset.csrf,wake=JSON.parse(box.dataset.wake);
const log=$('talk-log'),state=$('talk-state');
const Rec=window.SpeechRecognition||window.webkitSpeechRecognition;
let handsFree=false,speaking=false,busy=false,rec=null,recorder=null,awakeUntil=0,review=false;
const el=(tag,cls,text)=>{const e=document.createElement(tag);e.className=cls;e.textContent=text;return e};
function add(text,who){log.appendChild(el('div','say '+who,text));log.scrollTop=log.scrollHeight}
function status(){state.textContent=recorder?'recording':speaking?'speaking':handsFree?
 (review||Date.now()<awakeUntil?'listening':'waiting for my name'):'microphone off'}
function listen(){if(!handsFree||speaking||busy||recorder||rec)return;rec=new Rec();rec.lang='en-IN';
 rec.onresult=e=>{const t=e.results[e.results.length-1][0].transcript.trim();
  const low=t.toLowerCase().replace(/^(hey|hi|ok|okay)[ ,]+/,'');
  if(review||Date.now()<awakeUntil||wake.some(w=>low.startsWith(w)))send({text:t})};
 rec.onerror=e=>{if(e.error==='not-allowed'||e.error==='service-not-allowed'){setHandsFree(false);
  add('The browser did not allow the microphone.','pa')}};
 rec.onend=()=>{rec=null;setTimeout(listen,300)};try{rec.start()}catch(e){rec=null}status()}
function hush(){if(rec){rec.onresult=null;rec.abort()}}
function speak(text){if(!window.speechSynthesis||!text)return;speechSynthesis.cancel();hush();speaking=true;
 const u=new SpeechSynthesisUtterance(text.slice(0,900));u.lang='en-IN';
 u.onend=u.onerror=()=>{speaking=false;awakeUntil=Date.now()+30000;status();listen();setTimeout(status,30500)};
 speechSynthesis.speak(u);status()}
function show(j){(j.messages||[]).forEach(m=>add(m,'pa'));review=j.review;
 const choices=$('talk-choices');choices.textContent='';
 let list=(j.buttons||[]).map(([id,title])=>[title,{button:id}]);
 if(review)list=[j.confirm?'Confirm':'Approved','Rework','Skip','Stop review'].map(t=>[t,{text:t}]);
 list.forEach(([title,body])=>{const b=el('button','',title);b.type='button';
  b.onclick=()=>send(body,title);choices.appendChild(b)});
 if(j.panel){$('talk-title').textContent=j.panel.title;const p=$('talk-panel');p.textContent='';
  if(!j.panel.items.length)p.appendChild(el('p','empty','Nothing here.'));
  j.panel.items.forEach(i=>{const d=el('div','item'+(i.current?' current':''),'');
   d.appendChild(el('b','',i.title));d.appendChild(el('div','muted',i.body));p.appendChild(d)})}
 if(handsFree||j.spoken)speak((j.messages||[]).join('. '))}
async function post(url,body,type,spoken){busy=true;hush();
 try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':type,'X-CSRF':csrf},body});
  const j=await r.json().catch(()=>({}));
  if(!r.ok){add(j.detail||'That did not go through. Reload the page.','pa')}
  else{if(j.heard)add(j.heard,'me');j.spoken=spoken;show(j)}}
 catch(e){add('I could not reach the server.','pa')}
 busy=false;status();listen()}
function send(body,label){if(busy)return;add(label||body.text,'me');
 post('/dashboard/talk',JSON.stringify(body),'application/json')}
$('talk-form').onsubmit=e=>{e.preventDefault();const i=$('talk-input');const t=i.value.trim();
 if(t&&!busy){i.value='';send({text:t})}};
function setHandsFree(on){handsFree=on;$('talk-listen').setAttribute('aria-pressed',on);
 if(on)listen();else{hush();if(window.speechSynthesis)speechSynthesis.cancel();speaking=false}status()}
$('talk-listen').onclick=()=>{if(!Rec){add('This browser cannot listen hands-free. Use Record a message, '
 +'or Chrome.','pa');return}setHandsFree(!handsFree)};
$('talk-record').onclick=async()=>{const b=$('talk-record');
 if(recorder){recorder.stop();return}
 try{const stream=await navigator.mediaDevices.getUserMedia({audio:true});hush();
  if(window.speechSynthesis)speechSynthesis.cancel();speaking=false;
  const parts=[];recorder=new MediaRecorder(stream);
  recorder.ondataavailable=e=>parts.push(e.data);
  recorder.onstop=()=>{stream.getTracks().forEach(t=>t.stop());const type=recorder.mimeType||'audio/webm';
   recorder=null;b.textContent='Record a message';b.setAttribute('aria-pressed',false);
   post('/dashboard/talk/voice',new Blob(parts,{type}),type,true)};
  recorder.start();b.textContent='Stop and send';b.setAttribute('aria-pressed',true);status();
  const mine=recorder;setTimeout(()=>{if(recorder===mine)mine.stop()},60000)}
 catch(e){add('The browser did not allow the microphone.','pa')}};
})();
"""
