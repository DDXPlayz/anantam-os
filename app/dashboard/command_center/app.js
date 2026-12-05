/* A.R.T.H.U.R. command center (ADR-0009). Plain script, no libraries, nothing loaded from outside.
   All text from the server is inserted with textContent, never as HTML.
   Live: the server sends "changed" on /api/v1/events; the page asks for /api/v1/state again and redraws. */
(() => {
'use strict';
const body = document.body;
const CSRF = body.dataset.csrf, NAME = body.dataset.name, WAKE = JSON.parse(body.dataset.wake || '[]');
const $ = id => document.getElementById(id);

// ---- tiny DOM builder --------------------------------------------------------------------------------------------
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k === 'style') e.style.cssText = v;            // CSSOM, allowed by the strict CSP
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    e.appendChild(typeof kid === 'string' || typeof kid === 'number' ? document.createTextNode(String(kid)) : kid);
  }
  return e;
}
const put = (root, ...kids) => kids.flat(Infinity).forEach(k => { if (k) root.appendChild(k); });
const card = (...kids) => h('div', {class: 'card'}, ...kids);
const title = (text, note) => h('h2', {}, text, note !== undefined && note !== null
  ? h('span', {class: 'n'}, typeof note === 'object' ? note : String(note)) : null);
const list = (items, empty, cls) => items && items.length
  ? h('ul', {class: 'list ' + (cls || '')}, items.map(i => h('li', {}, i))) : h('p', {class: 'empty', text: empty});
const words = s => String(s || '').replace(/_/g, ' ');

function toast(text, err) {
  const t = h('div', {class: 'toast' + (err ? ' err' : ''), role: 'status', text});
  $('toasts').appendChild(t); setTimeout(() => t.remove(), 6000);
}

// ---- talking to the server ------------------------------------------------------------------------------------------
async function post(url, payload) {
  const r = await fetch(url, {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-CSRF': CSRF}, body: JSON.stringify(payload || {})});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || (r.status === 401 ? 'Signed out. Ask the PA for a new dashboard link.'
                                                           : 'That did not go through.'));
  return j;
}
async function act(button, url, payload) {
  if (button) button.disabled = true;
  try {
    const j = await post(url, payload);
    (j.messages || []).forEach(m => addSay(m, 'pa'));
    if (j.state) { S = j.state; draw(true); }
    return j;
  } catch (e) { toast(e.message, true); if (button) button.disabled = false; }
}

// ---- state and drawing ----------------------------------------------------------------------------------------------
let S = null, view = (location.hash || '#command').slice(1), held = false;
const ui = {approvals: 'mine', kind: 'all'};
const VIEWS = [
  ['command', 'Command center', () => S.stats.approvals + S.stats.jobs || null],
  ['approvals', 'Approvals', () => S.stats.approvals || null],
  ['jobs', 'Your jobs', () => S.stats.jobs || null],
  ['leads', 'Leads & calls', () => S.leads ? (S.calls && S.calls.waiting.length) || null : undefined],
  ['away', 'Away & brief', () => S.away ? (S.away.on ? 'on' : null) : undefined],
  ['departments', 'Departments', () => null],
  ['system', 'System', () => S.stats.health || null],
  ['team', 'Team', () => S.team ? null : undefined],
];

async function load() {
  try {
    const r = await fetch('/api/v1/state', {credentials: 'same-origin', cache: 'no-store'});
    if (r.status === 401) { setLive(false, 'signed out'); toast('Signed out. Send "dashboard" to the PA for a new link.', true); return; }
    if (!r.ok) throw new Error();
    S = await r.json(); draw(false);
  } catch (e) { setLive(false, 'offline'); }
}

function typing() {
  const a = document.activeElement;
  return a && $('view').contains(a) && a.tagName === 'INPUT' && a.type !== 'checkbox' && a.value;
}

function draw(force) {
  if (!S) return;
  if (!force && typing()) { held = true; return; }        // don't wipe what someone is typing; redraw after
  held = false;
  const ok = VIEWS.filter(([id, , badge]) => badge() !== undefined);
  if (!ok.some(([id]) => id === view)) view = 'command';
  const nav = $('nav'); nav.textContent = '';
  ok.forEach(([id, label, badge]) => {
    const b = badge();
    nav.appendChild(h('button', {type: 'button', 'aria-current': id === view ? 'page' : null,
      onclick: () => go(id)}, h('span', {text: label}), b ? h('span', {class: 'badge', text: String(b)}) : null));
  });
  const pill = $('status-pill');
  const st = {ok: ['System status · optimal', ''], basic: ['Basic mode · no AI keys', 'attn'],
              attention: [`Attention · ${S.stats.health} issue${S.stats.health === 1 ? '' : 's'}`, 'attn'],
              paused: ['Paused', 'attn']}[S.status] || ['', ''];
  pill.className = 'pill hud ' + st[1]; pill.lastChild.textContent = st[0];
  const banner = $('banner'); banner.textContent = '';
  if (S.kill_switches.length) banner.appendChild(h('div', {class: 'banner', text: 'Paused: ' + S.kill_switches.join(', ')}));
  if (S.away && S.away.on) banner.appendChild(h('div', {class: 'banner',
    text: 'Away mode is on' + (S.away.back_on ? ` until ${S.away.back_on}` : '') + ': only urgent things reach your chat.'}));
  $('generated').textContent = S.generated_at;
  const root = $('view'), y = window.scrollY; root.textContent = '';
  ({command: vCommand, approvals: vApprovals, jobs: vJobs, leads: vLeads, away: vAway,
    departments: vDepartments, system: vSystem, team: vTeam})[view](root);
  window.scrollTo(0, y);
  drawLog();
}
function go(id) {
  view = id; history.replaceState(null, '', '#' + id); window.scrollTo(0, 0);
  $('rail').classList.remove('open'); $('menu').setAttribute('aria-expanded', 'false'); draw(true); $('view').focus();
}
document.addEventListener('focusout', () => setTimeout(() => { if (held && !typing()) draw(true); }, 50));

// ---- views ----------------------------------------------------------------------------------------------------------
function stat(label, value, hot, to) {
  return h('button', {type: 'button', class: 'stat' + (hot ? ' hot' : ''), onclick: to ? () => go(to) : null},
    h('b', {text: String(value)}), h('span', {class: 'hud muted', text: label}));
}

function vCommand(root) {
  const s = S.stats;
  const stats = [stat('Approvals', s.approvals, s.approvals, 'approvals'), stat('Your jobs', s.jobs, s.jobs, 'jobs')];
  if (S.leads) stats.push(stat('Leads', s.leads, false, 'leads'));
  if (S.calls) stats.push(stat('Calls booked', S.calls.agreed.length, false, 'leads'));
  stats.push(stat('AI models live', s.models ? `${s.models_live}/${s.models}` : '0', false, 'system'),
             stat('Health issues', s.health, s.health, 'system'));
  const needs = [];
  if (s.approvals) needs.push(h('span', {}, h('a', {href: '#approvals', onclick: e => { e.preventDefault(); go('approvals'); }},
    `${s.approvals} waiting for your approval`)));
  S.jobs.slice(0, 3).forEach(j => needs.push(h('span', {}, h('span', {class: 'tag', text: 'job'}), j.title,
    j.due ? h('span', {class: 'due', text: ` · by ${j.due}`}) : null)));
  if (S.calls) {
    S.calls.waiting.forEach(c => needs.push(h('span', {}, h('span', {class: 'tag warn', text: 'call'}),
      `${c.org} wants a call: tell me when you're free`)));
    S.calls.agreed.slice(0, 3).forEach(c => needs.push(h('span', {}, h('span', {class: 'tag ok', text: 'call'}),
      `${c.org}: ${c.when}`)));
  }
  put(root, 
    h('section', {class: 'hero'},
      h('div', {}, title('Core overview'), card(h('div', {class: 'stats'}, stats))),
      h('div', {class: 'core-col'}, title(`Talk to ${NAME}`, 'text or voice, same as Telegram'),
        h('div', {class: 'card core'},
          h('button', {type: 'button', class: 'orb', id: 'orb', 'data-state': voice.orb,
            'aria-label': 'Hands-free on or off', onclick: toggleHandsFree},
            h('span', {class: 'r1'}), h('span', {class: 'r2'}), h('span', {class: 'r3'}), h('span', {class: 'r4'}),
            h('b', {text: body.dataset.pa})),
          h('div', {class: 'orb-state', id: 'orb-state', role: 'status', text: orbWords()}),
          h('div', {class: 'log', id: 'talk-log', 'aria-live': 'polite'}),
          h('div', {class: 'choices', id: 'talk-choices'}))),
      h('div', {}, title('Needs you now'), card(list(needs, 'Nothing needs you right now.')),
        title('Live feed'), card(list(S.events.slice(0, 7).map(e => h('span', {class: 'feed-row'},
          h('span', {text: words(e.type).replace(/\./g, ' ')}), ' ', h('span', {class: 'muted', text: e.at}))),
          'Nothing yet.', 'feed')))),
    h('div', {class: 'grid'},
      S.brief ? h('div', {}, title("Today's brief", S.brief.mode), card(h('p', {class: 'brief', text: S.brief.text}),
        h('div', {class: 'row'}, h('button', {type: 'button', onclick: () => speak(S.brief.text)}, 'Read it to me')))) : null,
      h('div', {}, title(panel ? panel.title : 'Side panel'), card(panelBody())),
      S.unconfirmed.length ? h('div', {}, title('Numbers to confirm', S.unconfirmed.length),
        card(list(S.unconfirmed.map(u => h('span', {}, h('span', {class: 'tag', text: words(u.kind)}),
          (u.approximate ? 'about ' : '') + String(u.value).slice(0, 200), h('span', {class: 'muted', text: ' (reply in chat to confirm)'}))), ''))) : null));
  drawChoices();
}

function panelBody() {
  if (!panel) return h('p', {class: 'empty', text: 'Say "what\'s my review?" or ask about leads, mail or to-dos.'});
  if (!panel.items.length) return h('p', {class: 'empty', text: 'Nothing here.'});
  return h('div', {}, panel.items.map(i => h('div', {class: 'copy' + (i.current ? ' current' : '')},
    h('b', {text: i.title}), h('div', {class: 'muted draft', text: i.body}))));
}

function approvalCard(a) {
  const thumbs = (a.media || []).map((m, i) => h('img', {src: '/dashboard/media/' + encodeURIComponent(m), alt: `photo ${i + 1}`, loading: 'lazy'}));
  return card(
    h('span', {class: 'tag', text: `${words(a.kind)} · ${a.channel}`}), a.tier ? h('span', {class: 'tag', text: `tier ${a.tier}`}) : null,
    a.can_approve ? null : h('span', {class: 'tag warn', text: 'waiting for someone else'}),
    thumbs.length ? h('div', {class: 'thumbs'}, thumbs) : null,
    h('div', {class: 'draft', text: a.draft}),
    a.can_approve ? h('div', {class: 'row'},
      h('button', {type: 'button', class: 'primary', onclick: e => act(e.currentTarget, `/api/v1/approvals/${encodeURIComponent(a.id)}/approve`)}, 'Approve'),
      h('button', {type: 'button', onclick: e => act(e.currentTarget, `/api/v1/approvals/${encodeURIComponent(a.id)}/reject`)}, 'Reject'),
      h('button', {type: 'button', onclick: () => { sendTalk({button: 'changes:' + a.id}, 'Ask for changes'); $('dock-input').focus(); }}, 'Ask for changes'))
      : null);
}

function vApprovals(root) {
  const kinds = ['all', ...new Set(S.approvals.map(a => a.kind))];
  const shown = S.approvals.filter(a => (ui.approvals === 'all' || a.can_approve) && (ui.kind === 'all' || a.kind === ui.kind));
  const chip = (label, on, fn) => h('button', {type: 'button', 'aria-pressed': on ? 'true' : 'false', onclick: fn}, label);
  put(root, title('Waiting for approval', `${S.stats.approvals} for you`),
    h('div', {class: 'chips'},
      chip('For me', ui.approvals === 'mine', () => { ui.approvals = 'mine'; draw(true); }),
      chip('Everyone', ui.approvals === 'all', () => { ui.approvals = 'all'; draw(true); }),
      kinds.map(k => chip(k === 'all' ? 'All kinds' : words(k), ui.kind === k, () => { ui.kind = k; draw(true); })),
      chip('Review by voice', false, () => sendTalk({text: "what's my review"}, "What's my review?"))),
    shown.length ? shown.map(approvalCard) : h('p', {class: 'empty', text: 'Nothing waiting.'}));
}

function vJobs(root) {
  put(root, title('Your jobs', S.jobs.length));
  if (!S.jobs.length) { put(root, h('p', {class: 'empty', text: 'Nothing for you to do right now. New jobs also arrive in chat.'})); return; }
  S.jobs.forEach(j => {
    const id = encodeURIComponent(j.id);
    const note = h('input', {type: 'text', maxlength: '300', placeholder: 'Stuck? Say what is in the way', 'aria-label': 'What is in the way'});
    const link = j.link && /^https?:\/\//.test(j.link) ? h('a', {class: 'btn', href: j.link, target: '_blank', rel: 'noopener noreferrer'}, 'Open the link') : null;
    put(root, h('div', {class: 'card job'}, h('h3', {text: j.title}), h('div', {class: 'muted', text: j.why}),
      j.due ? h('div', {class: 'due', text: 'By ' + j.due}) : null,
      h('ol', {class: 'steps'}, j.steps.map((s, i) => h('li', {}, h('input', {type: 'checkbox', 'aria-label': `step ${i + 1}`}), h('span', {text: s})))),
      j.copy.map(([label, text]) => h('div', {class: 'copy'}, h('b', {class: 'muted', text: label}), ' ',
        h('button', {type: 'button', class: 'small', onclick: e => { navigator.clipboard.writeText(text); e.currentTarget.textContent = 'Copied'; }}, 'Copy'),
        h('pre', {text}))),
      h('div', {class: 'row'}, link,
        j.claimed ? null : h('button', {type: 'button', onclick: e => act(e.currentTarget, `/api/v1/jobs/${id}/claim`)}, "I'll do it"),
        h('button', {type: 'button', class: 'primary', onclick: e => act(e.currentTarget, `/api/v1/jobs/${id}/done`)}, 'Done')),
      h('form', {class: 'row', onsubmit: e => { e.preventDefault(); if (!note.value.trim()) { note.focus(); return; }
        act(e.submitter, `/api/v1/jobs/${id}/cant`, {note: note.value}); }}, note, h('button', {type: 'submit'}, "Can't do it"))));
  });
}

function funnelBars(f) {
  const rows = [['Leads found', f.leads], ['Emailed', f.sent], ['Replied', f.replied], ['In conversation', f.in_conversation],
                ['Promising', f.promising], ['Ready for a call', f.ready_for_call], ['Meetings', f.meetings], ['Won', f.won]];
  const top = Math.max(1, f.leads || 0);
  return h('div', {class: 'funnel', role: 'list'}, rows.map(([label, n]) => h('div', {class: 'bar', role: 'listitem'},
    h('span', {text: label}), h('span', {class: 'track'}, h('span', {class: 'fill', style: `width:${Math.round(100 * (n || 0) / top)}%`})),
    h('b', {text: (n || 0).toLocaleString('en-IN')}))),
    f.declined ? h('div', {class: 'muted small-text', text: `${f.declined} declined`}) : null);
}

function vLeads(root) {
  const L = S.leads, C = S.calls;
  put(root, h('div', {class: 'grid'},
    h('div', {}, title('Funnel', h('a', {href: '/dashboard/export/leads.csv', text: 'download leads'})),
      card(h('p', {class: 'muted', text: L.words}), funnelBars(L.total)),
      L.departments.length ? card(list(L.departments.map(d => h('span', {}, h('b', {text: d.name[0].toUpperCase() + d.name.slice(1) + ': '}), d.words)), '')) : null),
    C ? h('div', {}, title('Calls with leads'), card(
      list([...C.agreed.map(c => h('span', {}, h('span', {class: 'tag ok', text: 'booked'}), `${c.when}: ${c.org}`)),
            ...C.offered.map(c => h('span', {}, h('span', {class: 'tag', text: 'offered'}), `${c.org}: ${c.slots.join(' or ')}`))],
        'No calls booked or offered yet.'),
      C.waiting.length ? h('div', {}, h('h3', {text: 'Waiting for a time from you', style: 'margin-top:14px'}),
        C.waiting.map(w => {
          const when = h('input', {type: 'text', placeholder: "When you're free, e.g. Thursday after 5", 'aria-label': `When you're free for ${w.org}`});
          return h('form', {class: 'row', onsubmit: e => { e.preventDefault(); if (!when.value.trim()) return when.focus();
            sendTalk({text: `free for ${w.org}: ${when.value.trim()}`}); when.value = ''; }},
            h('b', {text: w.org}), C.can_answer ? when : null, C.can_answer ? h('button', {type: 'submit'}, 'Propose times') : null);
        })) : null)) : null),
    title('Promising', L.promising.length),
    card(L.promising.length ? h('table', {}, h('tr', {}, ['Organisation', 'Reply', 'Stage', 'With', 'Department'].map(t => h('th', {text: t}))),
      L.promising.map(p => h('tr', {}, [p.org, p.reply, words(p.stage), p.owner || '', p.department].map(t => h('td', {text: t})))))
      : h('p', {class: 'empty', text: 'None yet.'})),
    h('div', {class: 'grid'},
      h('div', {}, title('Active leads', L.rows.length), card(L.rows.length ? h('table', {},
        h('tr', {}, ['Organisation', 'Stage', 'Next', 'Owner'].map(t => h('th', {text: t}))),
        L.rows.map(r => h('tr', {}, [r.org, r.stage + (r.reply ? ` (${r.reply})` : ''), r.next || '', r.owner || ''].map(t => h('td', {text: t})))))
        : h('p', {class: 'empty', text: 'No active leads.'}))),
      S.mailbox ? h('div', {}, title('Mailbox'), card(S.mailbox.map(m => h('details', {}, h('summary', {}, m.title, ' ', h('span', {class: 'muted', text: String(m.rows.length)})),
        h('p', {class: 'muted', text: m.hint}), list(m.rows, 'None.'))))) : null,
      h('div', {}, title('Opportunities', h('a', {href: '/dashboard/export/opportunities.csv', text: 'download'})),
        card(list(S.opportunities.map(o => h('span', {}, h('span', {class: 'tag', text: words(o.status)}), o.name,
          h('span', {class: 'muted', text: ` · ${o.kind} · ${o.deadline}`}))), 'None found yet.')))));
}

function vAway(root) {
  const A = S.away;
  const until = h('input', {type: 'date', 'aria-label': "The day you're back", min: new Date(Date.now() + 864e5).toISOString().slice(0, 10)});
  put(root, h('div', {class: 'grid'},
    h('div', {}, title('Away mode', A.on ? 'on' : 'off'), card(
      A.on ? h('div', {},
        h('p', {}, 'Only urgent things reach your chat: money, legal or registration, children, press, a lead asking for a call within 48 hours, and system failures. Everything else waits for one digest each morning.'),
        h('p', {}, h('b', {text: A.back_on ? `Back on ${A.back_on}` : 'Until you say "I\'m back"'}),
          h('span', {class: 'muted', text: ` · ${A.held} held · ${A.urgent} urgent sent`})),
        list(A.held_preview, 'Nothing held yet.'),
        h('div', {class: 'row'}, h('button', {type: 'button', class: 'primary', onclick: e => act(e.currentTarget, '/api/v1/away', {on: false})}, "I'm back")))
      : h('form', {onsubmit: e => { e.preventDefault(); act(e.submitter, '/api/v1/away', {on: true, until: until.value || null}); }},
        h('p', {}, 'Going away? Work carries on within your mandates and standing approvals. Only urgent things reach you; the rest comes as one digest each morning.'),
        h('div', {class: 'row'}, h('label', {}, "Back on ", until), h('button', {type: 'submit', class: 'primary'}, 'Turn on away mode')),
        h('p', {class: 'muted small-text', text: 'Leave the date empty to stay away until you say "I\'m back".'})),
      h('p', {class: 'muted', text: A.acting.length ? `Acting founder: ${A.acting.join(', ')} (gets the approval cards).`
        : 'No acting founder is set, so approvals wait for you. In chat: "acting founder: Name until 15/12".'}))),
    S.brief ? h('div', {}, title(A.on ? "Today's digest comes instead of the brief" : "Today's brief", S.brief.mode),
      card(h('p', {class: 'brief', text: S.brief.text}), S.brief.worry ? h('p', {class: 'due', text: S.brief.worry}) : null,
        h('div', {class: 'row'}, h('button', {type: 'button', onclick: () => speak(S.brief.text)}, 'Read it to me')))) : null));
}

function vDepartments(root) {
  const groups = {};
  (S.backlog || []).forEach(b => { const m = /^\[([^\]]+)\]\s*(.*)$/.exec(b); const k = m ? m[1] : 'other'; (groups[k] = groups[k] || []).push(m ? m[2] : b); });
  put(root, h('div', {class: 'grid'},
    S.backlog ? h('div', {}, title('Department lists', S.backlog.length), card(Object.keys(groups).length
      ? Object.entries(groups).map(([k, items]) => h('details', {open: true}, h('summary', {}, h('b', {text: k}), ' ', h('span', {class: 'muted', text: String(items.length)})), list(items, '')))
      : h('p', {class: 'empty', text: 'Nothing open.'}))) : null,
    S.leads && S.leads.departments.length ? h('div', {}, title('Outreach by department'), card(list(S.leads.departments.map(d => h('span', {}, h('b', {text: d.name + ': '}), d.words)), ''))) : null,
    S.pipelines ? h('div', {}, title('Pipelines'), card(list(S.pipelines, 'None yet.'))) : null,
    S.autonomy ? h('div', {}, title('On my own', 'say "manual" to take back'), card(list(S.autonomy, 'Nothing yet: everything comes to you first.'))) : null,
    h('div', {}, title('Upcoming sessions', 'you told me'), card(list(S.upcoming, 'None noted.'))),
    h('div', {}, title('Numbers to confirm', S.unconfirmed.length), card(list(S.unconfirmed.map(u => `${words(u.kind)}: ${u.approximate ? 'about ' : ''}${String(u.value).slice(0, 200)}`), 'Everything recorded has been confirmed.')))));
}

function vSystem(root) {
  put(root, h('div', {class: 'grid'},
    S.health ? h('div', {}, title('Health', S.health.length), card(list(S.health, 'All good.', 'health'))) : null,
    h('div', {}, title('AI models', `${S.stats.fell_back} fell back in 24h`), card(list(S.routes.map(r => h('span', {},
      h('span', {class: 'tag' + (r.available ? ' ok' : ''), text: r.available ? 'live' : 'off'}), r.name,
      h('span', {class: 'muted', text: ` · ${r.used} calls today` + (r.left_today !== null && r.left_today !== undefined ? ` · ${r.left_today} left (${r.measured ? 'measured' : 'published'})` : '')}))), 'No models.'))),
    h('div', {}, title('Paused'), card(list(S.kill_switches, 'Nothing is paused.'))),
    h('div', {}, title('Recent activity'), card(list(S.events.map(e => h('span', {}, h('span', {class: 'muted', text: e.at + ' '}), words(e.type).replace(/\./g, ' '))), 'Nothing yet.')))));
}

function vTeam(root) {
  put(root, title('Team', S.team.length), card(h('table', {},
    h('tr', {}, ['Person', 'Access'].map(t => h('th', {text: t}))),
    S.team.map(p => h('tr', {}, h('td', {}, h('b', {text: p.name}), p.founder ? h('span', {class: 'tag', text: 'founder'}) : null),
      h('td', {}, p.permissions.length ? p.permissions.map(x => h('span', {class: 'perm', text: x})) : h('span', {class: 'muted', text: 'none'})))))),
    h('p', {class: 'muted', text: 'Roles change in chat ("make Asha social media lead") so every change is checked and recorded.'}));
}

// ---- the conversation -------------------------------------------------------------------------------------------------
let log = [], panel = null, choices = [], review = false, confirmWord = false;
try { log = JSON.parse(sessionStorage.getItem('aos-talk') || '[]'); } catch (e) { log = []; }
function addSay(text, who) {
  if (!text) return;
  log.push([who, String(text)]); log = log.slice(-60);
  try { sessionStorage.setItem('aos-talk', JSON.stringify(log)); } catch (e) { /* private mode */ }
  if (who === 'pa') $('dock-reply').textContent = `${NAME}: ${text}`;
  drawLog();
}
function drawLog() {
  const el = $('talk-log'); if (!el) return;
  el.textContent = '';
  if (!log.length) el.appendChild(h('p', {class: 'empty', text: `Say "${NAME}" with hands-free on, or type below.`}));
  log.forEach(([who, text]) => el.appendChild(h('div', {class: 'say ' + who, text})));
  el.scrollTop = el.scrollHeight;
}
function drawChoices() {
  const el = $('talk-choices'); if (!el) return;
  el.textContent = '';
  let items = choices.map(([id, t]) => [t, {button: id}]);
  if (review) items = [confirmWord ? 'Confirm' : 'Approved', 'Rework', 'Skip', 'Stop review'].map(t => [t, {text: t}]);
  items.forEach(([t, b]) => el.appendChild(h('button', {type: 'button', class: 'small', onclick: () => sendTalk(b, t)}, t)));
}
function showReply(j, spoken) {
  (j.messages || []).forEach(m => addSay(m, 'pa'));
  review = !!j.review; confirmWord = !!j.confirm; choices = j.buttons || [];
  if (j.panel) panel = j.panel;
  if (view === 'command') draw(true); else drawChoices();
  if (voice.handsFree || spoken) speak((j.messages || []).join('. '));
  load();                                                   // what was said may have changed the lists
}
async function postTalk(url, payload, type, spoken) {
  voice.busy = true; setOrb('thinking');
  try {
    const r = await fetch(url, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': type, 'X-CSRF': CSRF}, body: payload});
    const j = await r.json().catch(() => ({}));
    if (!r.ok) addSay(j.detail || 'That did not go through. Reload the page.', 'pa');
    else { if (j.heard) addSay(j.heard, 'me'); showReply(j, spoken); }
  } catch (e) { addSay('I could not reach the server.', 'pa'); }
  voice.busy = false; setOrb(); listen();
}
function sendTalk(b, label) {
  if (voice.busy) return;
  addSay(label || b.text, 'me');
  postTalk('/dashboard/talk', JSON.stringify(b), 'application/json');
}
$('dock-form').addEventListener('submit', e => {
  e.preventDefault(); const i = $('dock-input'), t = i.value.trim();
  if (t && !voice.busy) { i.value = ''; sendTalk({text: t}); }
});
$('dock-orb').addEventListener('click', () => go('command'));

// ---- voice: hands-free (browser speech), recording (our server, through the router), barge-in --------------------------
const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
const voice = {handsFree: false, speaking: false, busy: false, rec: null, recorder: null, awakeUntil: 0, saying: '', orb: 'idle'};
const BACKCHANNEL = new Set(['hmm', 'hm', 'uh huh', 'uh-huh', 'mm hmm', 'mm-hmm', 'okay', 'ok', 'right', 'yeah', 'yep', 'got it', 'sure']);
const CUES = ['wait', 'stop', 'hold on', 'actually', 'cancel', 'only', 'skip', ...WAKE];
// Mirrors app/voice/pipeline.py classify_interruption: what to do with speech heard while A.R.T.H.U.R. is talking.
function classify(text, spoken) {
  const norm = text.toLowerCase().replace(/[^a-z\s-]/g, ' ').replace(/\s+/g, ' ').trim();
  if (norm.length < 3) return 'noise';
  if (BACKCHANNEL.has(norm)) return 'backchannel';
  const said = new Set(String(spoken || '').toLowerCase().replace(/[^a-z\s-]/g, ' ').split(/\s+/).filter(Boolean));
  const ws = norm.split(/\s+/);
  if (said.size && ws.filter(w => said.has(w)).length / ws.length >= 0.7) return 'echo';     // its own voice
  if (CUES.some(c => norm.startsWith(c) || norm.includes(' ' + c))) return 'barge_in';
  return ws.length >= 3 ? 'barge_in' : 'backchannel';
}
function orbWords() {
  return {idle: voice.handsFree ? `say "${NAME}"` : 'microphone off', listening: 'listening', thinking: 'thinking',
          speaking: 'speaking · say "wait" to cut in', recording: 'recording'}[voice.orb];
}
function setOrb(s) {
  voice.orb = s || (voice.recorder ? 'recording' : voice.speaking ? 'speaking' : voice.busy ? 'thinking'
    : voice.handsFree && Date.now() < voice.awakeUntil ? 'listening' : 'idle');
  const o = $('orb'); if (o) o.dataset.state = voice.orb;
  $('dock-orb').dataset.state = voice.orb;
  const w = $('orb-state'); if (w) w.textContent = orbWords();
  $('talk-stop').hidden = !voice.speaking;
}
function listen() {
  if (!voice.handsFree || voice.busy || voice.recorder || voice.rec || !Rec) return;
  const rec = new Rec(); rec.lang = 'en-IN'; voice.rec = rec;
  rec.onresult = e => {
    const t = e.results[e.results.length - 1][0].transcript.trim(); if (!t) return;
    if (voice.speaking) {
      const kind = classify(t, voice.saying);
      if (kind !== 'barge_in') return;                      // "hmm", its own voice or noise: keep talking
      hushSpeech(); voice.awakeUntil = Date.now() + 30000;
      const rest = t.replace(/^(wait|stop|hold on|actually|cancel)[\s,.!]*/i, '');
      if (rest.split(/\s+/).length >= 2) sendTalk({text: rest}); else setOrb();
      return;
    }
    const low = t.toLowerCase().replace(/^(hey|hi|ok|okay)[ ,]+/, '');
    if (review || Date.now() < voice.awakeUntil || WAKE.some(w => low.startsWith(w))) sendTalk({text: t});
  };
  rec.onerror = e => { if (e.error === 'not-allowed' || e.error === 'service-not-allowed') { setHandsFree(false); addSay('The browser did not allow the microphone.', 'pa'); } };
  rec.onend = () => { voice.rec = null; setTimeout(listen, 300); };
  try { rec.start(); } catch (e) { voice.rec = null; }
  setOrb();
}
function hushListening() { if (voice.rec) { voice.rec.onresult = null; voice.rec.onend = null; voice.rec.abort(); voice.rec = null; } }
function hushSpeech() { if (window.speechSynthesis) speechSynthesis.cancel(); voice.speaking = false; voice.saying = ''; setOrb(); }
function speak(text) {
  if (!window.speechSynthesis || !text) return;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text.slice(0, 900)); u.lang = 'en-IN';
  voice.speaking = true; voice.saying = text;
  u.onend = u.onerror = () => { voice.speaking = false; voice.saying = ''; voice.awakeUntil = Date.now() + 30000; setOrb(); listen(); setTimeout(() => setOrb(), 30500); };
  speechSynthesis.speak(u); setOrb(); listen();
}
function setHandsFree(on) {
  voice.handsFree = on; $('talk-listen').setAttribute('aria-pressed', String(on));
  if (on) listen(); else { hushListening(); hushSpeech(); }
  setOrb();
}
function toggleHandsFree() {
  if (!Rec) { addSay('This browser cannot listen hands-free. Use Record, or Chrome.', 'pa'); return; }
  if (!voice.handsFree) addSay('Hands-free uses your browser\'s speech service, which may send the audio to the browser\'s maker (Google in Chrome). For anything private, use Record.', 'pa');
  setHandsFree(!voice.handsFree);
}
$('talk-listen').addEventListener('click', toggleHandsFree);
$('talk-stop').addEventListener('click', hushSpeech);
$('talk-record').addEventListener('click', async () => {
  const b = $('talk-record');
  if (voice.recorder) { voice.recorder.stop(); return; }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio: true});
    hushListening(); hushSpeech();
    const parts = [], rec = new MediaRecorder(stream); voice.recorder = rec;
    rec.ondataavailable = e => parts.push(e.data);
    rec.onstop = () => { stream.getTracks().forEach(t => t.stop()); const type = rec.mimeType || 'audio/webm';
      voice.recorder = null; b.textContent = 'Record'; b.setAttribute('aria-pressed', 'false');
      postTalk('/dashboard/talk/voice', new Blob(parts, {type}), type, true); };
    rec.start(); b.textContent = 'Stop and send'; b.setAttribute('aria-pressed', 'true'); setOrb('recording');
    setTimeout(() => { if (voice.recorder === rec) rec.stop(); }, 60000);
  } catch (e) { addSay('The browser did not allow the microphone.', 'pa'); }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && voice.speaking) hushSpeech();
  if (e.key === '/' && document.activeElement.tagName !== 'INPUT') { e.preventDefault(); $('dock-input').focus(); }
});
$('menu').addEventListener('click', () => { const open = $('rail').classList.toggle('open'); $('menu').setAttribute('aria-expanded', String(open)); });

// ---- live updates -----------------------------------------------------------------------------------------------------
let poll = null, soon = null;
function setLive(on, text) { const d = $('live-dot'); d.classList.toggle('on', on); d.textContent = text; }
function changed() { clearTimeout(soon); soon = setTimeout(load, 250); }
function connect() {
  if (!window.EventSource) { setLive(false, 'updating every 20s'); poll = setInterval(load, 20000); return; }
  const es = new EventSource('/api/v1/events');
  es.addEventListener('hello', () => { setLive(true, 'live'); if (poll) { clearInterval(poll); poll = null; } load(); });
  es.addEventListener('changed', changed);
  es.onerror = () => { setLive(false, 'reconnecting…'); if (!poll) poll = setInterval(load, 20000); };
}
const clock = () => { $('clock').textContent = new Date().toLocaleTimeString('en-IN', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', second: '2-digit'}); };
clock(); setInterval(clock, 1000);
window.addEventListener('hashchange', () => { const v = location.hash.slice(1); if (v && v !== view) go(v); });
load(); connect(); setOrb();
})();
