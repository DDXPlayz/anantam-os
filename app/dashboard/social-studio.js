/* The Social Studio (ADR-0018): photos in, posts out. One module for the command center and the phone app.
 *
 *   SocialStudio.mount(root, { phone, csrf, toast, decide, others, login })
 *     csrf()            the page's CSRF token
 *     toast(text, kind) the page's own notice
 *     decide(id, verb)  approve or reject through the page's own approval path
 *     others(skip)      HTML for posts that were not made in the studio (skip: approval ids already shown here)
 *     wireOthers(el)    connects that HTML's buttons
 *
 * Uploads and drafts live in this module, not in the page's DOM, so changing view never stops an upload.
 * Everything a person or a file name can contain goes through esc() before it is HTML.
 */
(function () {
  'use strict';
  const API = '/api/v1/studio';
  const IST = 'Asia/Kolkata';
  const PAGE = 60;
  const KIND = { single: 'PICTURE', dump: 'PHOTO DUMP', reel: 'REEL' };
  const STAGE = {
    making: ['BEING MADE', 'text-sky-300'], ready: ['READY TO SEND', 'text-white'], failed: ['NEEDS A LOOK', 'text-amber-300'],
    waiting: ['WAITING FOR APPROVAL', 'text-amber-300'], approved: ['APPROVED', 'text-emerald-300'], planned: ['PLANNED', 'text-emerald-300'],
    'to post': ['APPROVED · POST BY HAND', 'text-amber-300'], posted: ['POSTED', 'text-emerald-300'], rejected: ['REJECTED', 'text-crimson-hot'],
    changes: ['CHANGES ASKED', 'text-amber-300'], blocked: ['PULLED BACK', 'text-crimson-hot']
  };
  const BTN = 'px-3 py-2 rounded-lg font-hud text-[10px] tracking-widest disabled:opacity-40';
  const RED = `${BTN} bg-crimson hover:bg-crimson-bright text-white`;
  const DIM = `${BTN} bg-white/[0.06] border border-white/10 text-white hover:border-crimson/50`;
  const OKB = `${BTN} bg-emerald-500/20 border border-emerald-500/40 text-emerald-300`;
  const INPUT = 'w-full rounded-lg bg-black/70 border border-white/15 px-3 py-2 text-sm font-tech text-white outline-none focus:border-crimson-bright';
  const LABEL = 'block font-tech text-[11px] text-[#A2A2A6] mb-1';
  const HEAD = 'font-hud text-[10px] tracking-[0.2em] text-crimson-hot';

  const S = {
    el: null, body: null, over: null, opt: {}, tab: 'create', o: null, events: [], drafts: [], photos: [], total: 0, people: null,
    filter: { status: 'kept', event: '', category: '', who_in: '', text: '', min_score: 0, favourite: false, sort: 'newest' },
    picked: new Set(), picking: null, form: { kind: 'single', brief: '', event: '', channel: 'instagram', count: 0, photos: [], headline: '', caption: '' },
    drop: { event: '', name: '', day: '' }, up: { queue: [], total: 0, done: 0, bytes: 0, sent: 0, same: 0, failed: [], running: 0, batch: null },
    open: null, page: 0, blurring: false, showSafe: false, timer: null, loadedAt: 0, seq: 0
  };

  // ---------- small helpers ----------
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const toast = (t, k) => S.opt.toast(t, k);
  const day = iso => iso ? new Date(iso.slice(0, 10) + 'T12:00:00Z').toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }) : 'no date';
  const at = iso => new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: IST }) + ' IST';
  const localIst = iso => { if (!iso) return ''; const d = new Date(new Date(iso).getTime() + 330 * 60000); return d.toISOString().slice(0, 16); };
  const thumb = id => `${API}/photos/${encodeURIComponent(id)}/thumb`;
  const board = b => `${API}/boards/${b.split('/').map(encodeURIComponent).join('/')}`;
  const plural = (n, w) => `${n.toLocaleString('en-IN')} ${w}${n === 1 ? '' : 's'}`;
  const can = k => !!(S.o && S.o.can[k]);
  const icon = (n, c = 'w-4 h-4') => `<i data-lucide="${n}" class="${c}"></i>`;
  const icons = () => { if (window.lucide) window.lucide.createIcons(); };
  const opts = (list, value) => list.map(([v, t]) => `<option value="${esc(v)}" ${String(v) === String(value) ? 'selected' : ''}>${esc(t)}</option>`).join('');

  async function call(path, body, method) {
    const send = body !== undefined;
    const r = await fetch(API + path, { method: method || (send ? 'POST' : 'GET'), credentials: 'same-origin', cache: 'no-store',
      headers: send ? { 'Content-Type': 'application/json', 'X-CSRF': S.opt.csrf() } : {}, body: send ? JSON.stringify(body) : undefined });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) location.href = S.opt.login;
    if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : 'That did not go through.');
    return j;
  }
  const oops = e => toast(e.message || 'That did not go through.', 'error');

  // ---------- loading ----------
  async function refresh(force) {
    const seq = ++S.seq;
    try {
      const o = await call('/overview');
      if (seq !== S.seq) return;
      S.o = o;
      const jobs = [call('/drafts').then(j => { S.drafts = j.drafts; })];
      if (can('draft')) jobs.push(call('/events').then(j => { S.events = j.events; }));
      if (can('draft') && S.tab === 'photos') jobs.push(loadPhotos());
      if (can('draft') && S.tab === 'people') jobs.push(call('/people').then(j => { S.people = j; }));
      await Promise.all(jobs);
      if (seq !== S.seq) return;
      S.problem = '';
    } catch (e) { S.problem = e.message; }
    if (!can('draft') && ['create', 'photos', 'people'].includes(S.tab)) S.tab = 'posts';
    draw(force);
    if (S.open && S.open.draft) drawDraft();
    again();
  }
  async function loadPhotos(more) {
    const f = S.filter, q = new URLSearchParams({ limit: PAGE, offset: more ? S.photos.length : 0 });
    Object.entries(f).forEach(([k, v]) => { if (v) q.set(k, v); });
    q.set('status', f.status);
    if (!more && S.photos.length > PAGE) q.set('limit', Math.min(200, S.photos.length));
    const key = q.toString(); S.asked = key;
    const j = await call('/photos?' + key);
    if (S.asked !== key) return;
    S.photos = more ? S.photos.concat(j.photos) : j.photos; S.total = j.total;
  }
  // Look again soon while something is moving, and not at all when nothing is.
  function again() {
    clearTimeout(S.timer);
    const busy = S.up.running || (S.o && S.o.progress && S.o.progress.counts.waiting && !S.o.progress.paused) || S.drafts.some(d => d.stage === 'making');
    if (busy) S.timer = setTimeout(() => { if (S.el && S.el.isConnected) refresh(); else again(); }, 2500);
  }
  const typing = box => { const a = document.activeElement; return a && box && box.contains(a) && ['INPUT', 'TEXTAREA', 'SELECT'].includes(a.tagName) && a.type !== 'checkbox' && a.type !== 'file'; };

  // ---------- frame ----------
  function tabs() {
    const t = [];
    if (can('draft')) t.push(['create', 'CREATE'], ['photos', 'PHOTOS']);
    t.push(['posts', 'POSTS'], ['grid', 'GRID']);
    if (can('manage')) t.push(['people', 'PEOPLE']);
    t.push(['setup', 'SETUP']);
    return t;
  }
  function draw(force) { drawHead(); drawBody(force); }
  function drawHead() {
    if (!S.head) return;
    const n = { posts: S.drafts.filter(d => ['waiting', 'ready', 'changes', 'failed'].includes(d.stage)).length, photos: S.o && S.o.progress ? S.o.progress.counts.check : 0 };
    S.head.innerHTML = `<div class="flex gap-1.5 overflow-x-auto scrollbar-thin pb-1" role="tablist">${tabs().map(([k, t]) => `<button type="button" role="tab" aria-selected="${S.tab === k}" data-a="tab" data-tab="${k}" class="shrink-0 px-3 py-1.5 rounded-lg font-hud text-[10px] tracking-widest border ${S.tab === k ? 'bg-crimson/25 border-crimson-bright text-white' : 'bg-white/[0.03] border-white/10 text-[#96969B]'}">${t}${n[k] ? ` <span class="text-crimson-hot">${n[k]}</span>` : ''}</button>`).join('')}</div>${progressBar()}`;
    icons();
  }
  function drawBody(force) {
    if (!S.body || (!force && typing(S.body))) return;
    const views = { create: createView, photos: photosView, posts: postsView, grid: gridView, people: peopleView, setup: setupView };
    const html = S.problem && !S.o ? `<div class="hud-card rounded-xl p-6 text-sm text-[#DCDCDF]">${esc(S.problem)}</div>` : S.o ? views[S.tab]() : '<div class="p-8 text-center font-tech text-xs text-[#96969B]">Loading the studio.</div>';
    if (html === S.drawn) return;                                  // nothing changed: keep scroll positions and open details
    S.drawn = html; S.body.innerHTML = html;
    if (S.tab === 'posts' && S.opt.wireOthers) S.opt.wireOthers(S.body);
    icons();
  }

  function progressBar() {
    const u = S.up, p = S.o && S.o.progress; let out = '';
    if (u.running || u.failed.length || (u.total && u.done >= u.total && !u.seen)) {
      const pct = u.bytes ? Math.min(100, Math.round(100 * u.sent / u.bytes)) : 0;
      const said = u.running ? `Adding ${Math.min(u.done + 1, u.total)} of ${u.total}. Keep this page open until it finishes.` : `${plural(Math.max(0, u.total - u.failed.length - u.same), 'file')} added.`;
      out += `<div class="hud-card rounded-xl p-3 space-y-2"><div class="flex justify-between gap-3 font-tech text-xs text-white"><span>${said}${u.same ? ` ${plural(u.same, 'file')} already here.` : ''}</span>${u.running ? `<button type="button" data-a="up-stop" class="text-crimson-hot">STOP</button>` : `<button type="button" data-a="up-clear" class="text-[#96969B]">OK</button>`}</div>
        ${u.running ? `<div class="h-1.5 rounded bg-white/10 overflow-hidden"><div class="h-full bg-crimson-bright" style="width:${pct}%"></div></div>` : ''}
        ${u.failed.length ? `<details class="font-tech text-[11px] text-amber-300"><summary>${plural(u.failed.length, 'file')} not added</summary><ul class="mt-1 space-y-0.5">${u.failed.slice(0, 40).map(f => `<li>${esc(f.name)}: ${esc(f.why)}</li>`).join('')}</ul></details>${u.failed.some(f => f.file) ? `<button type="button" data-a="up-retry" class="${DIM}">TRY THOSE AGAIN</button>` : ''}` : ''}</div>`;
    }
    if (p && p.counts.waiting) {
      const m = p.seconds_left ? Math.max(1, Math.round(p.seconds_left / 60)) : 0;
      out += `<div class="hud-card rounded-xl p-3 flex items-center justify-between gap-3 font-tech text-xs text-white"><span>${p.paused ? 'Paused.' : 'Looking at photos.'} ${plural(p.counts.waiting, 'photo')} to go${m && !p.paused ? `, about ${plural(m, 'minute')}` : ''}. You can close this page.</span><button type="button" data-a="pause" data-on="${p.paused ? '' : '1'}" class="shrink-0 text-crimson-hot">${p.paused ? 'CARRY ON' : 'PAUSE'}</button></div>`;
    }
    return out ? `<div class="space-y-2 mt-3">${out}</div>` : '';
  }

  // ---------- create ----------
  function createView() {
    const f = S.form, seg = (k, t, sub) => `<button type="button" data-a="kind" data-kind="${k}" aria-pressed="${f.kind === k}" class="flex-1 text-left p-3 rounded-xl border ${f.kind === k ? 'bg-crimson/20 border-crimson-bright' : 'bg-white/[0.03] border-white/10'}"><div class="font-hud text-[10px] tracking-widest text-white">${t}</div><div class="text-xs text-[#A2A2A6] mt-1">${sub}</div></button>`;
    const ev = S.events.filter(e => e.photos);
    const auto = !f.photos.length;
    const recent = S.drafts.filter(d => d.can_edit).slice(0, 6);
    return `<div class="grid grid-cols-1 xl:grid-cols-[3fr_2fr] gap-4">
      <form data-form="create" class="hud-card rounded-xl p-4 space-y-4">
        <div class="${HEAD}">MAKE A POST</div>
        <div class="flex flex-wrap gap-2">${seg('single', 'ONE PICTURE', 'A designed cover')}${seg('dump', 'PHOTO DUMP', 'A cover and up to 9 pages')}${seg('reel', 'REEL', 'A tall video from photos')}</div>
        <label class="block"><span class="${LABEL}">What is it about?</span><textarea data-f="brief" rows="3" maxlength="600" placeholder="Robotics day at Sector 15. Put in any date, place or number you want shown." class="${INPUT}">${esc(f.brief)}</textarea></label>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label class="block"><span class="${LABEL}">Photos from</span><select data-f="event" class="${INPUT}">${opts([['', 'Any event that fits'], ...ev.map(e => [e.id, `${e.name} · ${day(e.day)} (${e.photos})`])], f.event)}</select></label>
          <label class="block"><span class="${LABEL}">Where it goes</span><select data-f="channel" class="${INPUT}">${opts([['instagram', 'Instagram'], ['linkedin', 'LinkedIn'], ['x', 'X']], f.channel)}</select></label>
        </div>
        <div class="flex flex-wrap items-center gap-2 font-tech text-xs text-[#A2A2A6]">
          <span>${auto ? 'Arthur picks the best photos that fit.' : `You picked ${plural(f.photos.length, 'photo')}.`}</span>
          <button type="button" data-a="pick-for-form" class="${DIM}">${auto ? 'PICK THEM MYSELF' : 'CHANGE'}</button>
          ${auto ? `<label class="flex items-center gap-2">How many <input data-f="count" type="number" min="0" max="24" value="${f.count || ''}" placeholder="${{ single: 3, dump: 9, reel: 6 }[f.kind]}" class="w-16 rounded-lg bg-black/70 border border-white/15 px-2 py-1 text-white"></label>` : '<button type="button" data-a="pick-clear" class="text-crimson-hot">LET ARTHUR PICK</button>'}
        </div>
        ${auto ? '' : `<div class="flex gap-1.5 overflow-x-auto scrollbar-thin">${f.photos.map(p => `<img src="${thumb(p)}" alt="" class="h-14 rounded border border-white/10">`).join('')}</div>`}
        <details ${f.headline || f.caption ? 'open' : ''}><summary class="font-tech text-xs text-crimson-hot cursor-pointer">Write the words yourself</summary><div class="space-y-3 mt-3">
          <label class="block"><span class="${LABEL}">Headline on the picture</span><input data-f="headline" maxlength="70" value="${esc(f.headline)}" class="${INPUT}"></label>
          <label class="block"><span class="${LABEL}">Caption</span><textarea data-f="caption" rows="3" maxlength="2200" class="${INPUT}">${esc(f.caption)}</textarea></label></div></details>
        <button type="submit" class="${RED}">MAKE IT</button>
      </form>
      <div class="hud-card rounded-xl p-4 space-y-3"><div class="${HEAD}">BEING WORKED ON</div>${recent.length ? recent.map(draftRow).join('') : '<p class="text-sm text-[#A2A2A6]">Nothing yet. What you make shows up here, ready to change and send.</p>'}</div>
    </div>`;
  }
  function draftRow(d) {
    return `<button type="button" data-a="open-draft" data-id="${esc(d.id)}" class="w-full flex items-center gap-3 p-2 rounded-lg bg-white/[0.03] border border-white/10 text-left hover:border-crimson/50">
      ${d.boards.length ? `<img src="${board(d.boards[0])}" alt="" class="w-12 h-14 object-cover rounded">` : `<span class="w-12 h-14 rounded bg-white/[0.06] flex items-center justify-center text-[#96969B]">${icon('image')}</span>`}
      <span class="min-w-0"><span class="block text-sm font-bold text-white truncate">${esc(d.headline || d.brief)}</span><span class="block font-tech text-[10px] ${(STAGE[d.stage] || STAGE.ready)[1]}">${(STAGE[d.stage] || [d.stage])[0]}${d.stage === 'making' ? ` · ${esc(d.step)}` : ''}</span></span></button>`;
  }

  // ---------- posts ----------
  function postsView() {
    const groups = [['TO FINISH', ['making', 'ready', 'failed', 'changes', 'blocked', 'rejected']], ['WAITING FOR APPROVAL', ['waiting']], ['APPROVED', ['approved', 'planned', 'to post', 'posted']]];
    const card = d => `<div class="hud-card rounded-xl p-3 space-y-2">
      <button type="button" data-a="open-draft" data-id="${esc(d.id)}" class="block w-full text-left space-y-2">
        <div class="aspect-[4/5] rounded-lg overflow-hidden bg-white/[0.04] flex items-center justify-center text-center">${d.boards.length ? `<img src="${board(d.boards[0])}" alt="${esc(d.headline)}" loading="lazy" class="w-full h-full object-cover ${d.stage === 'making' ? 'opacity-40' : ''}">` : `<span class="p-3 font-tech text-xs text-[#96969B]">${esc(d.stage === 'failed' ? d.problem : d.step || 'No picture yet')}</span>`}</div>
        <div class="flex justify-between gap-2 font-tech text-[10px]"><span class="text-crimson-hot">${esc(d.channel.toUpperCase())} · ${KIND[d.kind]}${d.boards.length > 1 ? ` · ${d.boards.length}` : ''}</span><span class="${(STAGE[d.stage] || STAGE.ready)[1]}">${(STAGE[d.stage] || [d.stage])[0]}</span></div>
        <div class="text-sm font-bold text-white">${esc(d.headline || d.brief)}</div>
        ${d.post_at ? `<div class="font-tech text-[11px] text-[#A2A2A6]">Goes out ${at(d.post_at)}</div>` : ''}
      </button>
      ${d.can_approve ? `<div class="flex gap-2"><button type="button" data-a="approve" data-id="${esc(d.id)}" class="${OKB}">APPROVE</button><button type="button" data-a="reject" data-id="${esc(d.id)}" class="${DIM}">REJECT</button></div>` : ''}</div>`;
    const out = groups.map(([t, st]) => { const l = S.drafts.filter(d => st.includes(d.stage)); return l.length ? `<section class="space-y-3"><h2 class="${HEAD}">${t}</h2><div class="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-4 gap-3">${l.map(card).join('')}</div></section>` : ''; }).join('');
    const rest = S.opt.others ? S.opt.others(new Set(S.drafts.map(d => d.request).filter(Boolean))) : '';
    return `<div class="space-y-6">${out || `<div class="hud-card rounded-xl p-6 text-sm text-[#A2A2A6]">No studio posts yet.${can('draft') ? ' Make one under Create.' : ''}</div>`}${rest ? `<section class="space-y-3"><h2 class="${HEAD}">POSTS FROM CHAT AND THE PLANNER</h2>${rest}</section>` : ''}</div>`;
  }

  // ---------- grid: how the profile will look ----------
  function gridView() {
    const order = { ready: 0, waiting: 1, approved: 2, planned: 2, 'to post': 3, posted: 4 };
    const l = S.drafts.filter(d => d.channel === 'instagram' && d.boards.length && d.stage in order).slice().sort((a, b) => order[a.stage] - order[b.stage] || (b.post_at || b.at).localeCompare(a.post_at || a.at));
    return `<div class="max-w-xl mx-auto space-y-3"><p class="text-sm text-[#A2A2A6]">Your next posts as they would sit together on ${S.o.handle ? esc('@' + S.o.handle.replace(/^@/, '')) : 'the profile'}, newest first. Only posts made here are shown.</p>
      ${l.length ? `<div class="grid grid-cols-3 gap-1">${l.map(d => `<button type="button" data-a="open-draft" data-id="${esc(d.id)}" class="relative aspect-[4/5] bg-white/[0.04]"><img src="${board(d.boards[0])}" alt="${esc(d.headline)}" loading="lazy" class="w-full h-full object-cover"><span class="absolute left-1 bottom-1 px-1.5 py-0.5 rounded bg-black/80 font-tech text-[9px] ${STAGE[d.stage][1]}">${STAGE[d.stage][0]}</span></button>`).join('')}</div>` : '<div class="hud-card rounded-xl p-6 text-sm text-[#A2A2A6]">Nothing for Instagram yet.</div>'}</div>`;
  }

  // ---------- photos ----------
  function dropBox() {
    const d = S.drop, evs = S.events.map(e => [e.id, `${e.name} · ${day(e.day)}`]);
    return `<div data-dropzone class="hud-card rounded-xl p-4 space-y-3">
      <div class="${HEAD}">ADD PHOTOS</div>
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <label class="block"><span class="${LABEL}">Which event?</span><select data-d="event" class="${INPUT}">${opts([['', 'Work it out from the dates'], ['new', 'A new event'], ...evs], d.event)}</select></label>
        ${d.event === 'new' ? `<label class="block"><span class="${LABEL}">Event name</span><input data-d="name" maxlength="80" value="${esc(d.name)}" placeholder="Robotics day, Sector 15" class="${INPUT}"></label><label class="block"><span class="${LABEL}">Day (leave empty to read it from the photos)</span><input data-d="day" type="date" value="${esc(d.day)}" class="${INPUT}"></label>` : ''}
      </div>
      <div class="rounded-xl border-2 border-dashed border-white/20 p-6 text-center space-y-3">
        <p class="text-sm text-white">${S.opt.phone ? 'Pick as many photos as you like.' : 'Drop hundreds of photos, a folder or a zip anywhere here.'}</p>
        <div class="flex flex-wrap justify-center gap-2">
          <label class="${RED} cursor-pointer">CHOOSE PHOTOS<input type="file" data-files multiple accept="image/*,video/*,.heic,.heif,.zip" class="hidden"></label>
          ${S.opt.phone ? '' : `<label class="${DIM} cursor-pointer">CHOOSE A FOLDER<input type="file" data-files webkitdirectory multiple class="hidden"></label>`}
        </div>
        <p class="font-tech text-[11px] text-[#96969B]">Each one is looked at, dated, scored and filed. Blurred, black, duplicate and screenshot ones are set aside for 30 days, never deleted at once.</p>
      </div></div>`;
  }
  function photosView() {
    const f = S.filter, c = S.o.progress.counts, ev = S.events.find(e => e.id === f.event);
    const chip = (st, t, n) => `<button type="button" data-a="status" data-status="${st}" class="shrink-0 px-3 py-1.5 rounded-lg font-hud text-[10px] tracking-widest border ${f.status === st ? 'bg-crimson/25 border-crimson-bright text-white' : 'bg-white/[0.03] border-white/10 text-[#96969B]'}">${t} ${n.toLocaleString('en-IN')}</button>`;
    const cats = [...new Set([...S.o.categories, 'people', 'things and places', 'video clip', 'screenshot', 'document', ...S.photos.map(p => p.category)].filter(Boolean))].sort();
    return `<div class="space-y-4">
      ${S.picking ? `<div class="hud-card rounded-xl p-3 flex flex-wrap items-center justify-between gap-2"><span class="text-sm text-white">Tap the photos for this post, in the order you want them.</span><span class="flex gap-2"><button type="button" data-a="pick-done" class="${RED}" ${S.picked.size ? '' : 'disabled'}>USE ${S.picked.size}</button><button type="button" data-a="pick-cancel" class="${DIM}">CANCEL</button></span></div>` : dropBox()}
      ${S.events.length ? `<div class="flex gap-2 overflow-x-auto scrollbar-thin pb-1">${S.events.slice(0, 60).map(e => `<button type="button" data-a="event" data-id="${esc(e.id)}" class="shrink-0 w-36 text-left rounded-xl overflow-hidden border ${f.event === e.id ? 'border-crimson-bright' : 'border-white/10'} bg-white/[0.03]">${e.cover ? `<img src="${thumb(e.cover)}" alt="" loading="lazy" class="w-full h-20 object-cover">` : '<span class="block w-full h-20 bg-white/[0.04]"></span>'}<span class="block p-2"><span class="block text-xs font-bold text-white truncate">${esc(e.name)}</span><span class="block font-tech text-[10px] text-[#96969B]">${day(e.day)} · ${e.photos}</span></span></button>`).join('')}</div>` : ''}
      ${ev ? `<div class="hud-card rounded-xl p-3 flex flex-wrap items-center justify-between gap-3"><div><div class="text-sm font-bold text-white">${esc(ev.name)}</div><div class="font-tech text-[11px] text-[#96969B]">${day(ev.day)} · ${plural(ev.photos, 'photo')} · ${ev.faces_allowed.length ? `faces may show on: ${ev.faces_allowed.join(', ')}` : 'faces are blurred on posts'}</div></div><div class="flex flex-wrap gap-2"><button type="button" data-a="event-post" class="${RED}">MAKE A POST</button><button type="button" data-a="event-edit" class="${DIM}">EDIT EVENT</button></div></div>` : ''}
      <div class="flex gap-1.5 overflow-x-auto scrollbar-thin">${chip('kept', 'KEPT', c.kept)}${chip('check', 'YOU DECIDE', c.check)}${chip('discarded', 'SET ASIDE', c.discarded)}${c.failed ? chip('failed', 'COULD NOT OPEN', c.failed) : ''}</div>
      <div class="grid grid-cols-2 md:grid-cols-5 gap-2">
        <input data-q="text" type="search" value="${esc(f.text)}" placeholder="Search photos" aria-label="Search photos" class="${INPUT} col-span-2">
        <select data-q="category" aria-label="Kind of photo" class="${INPUT}">${opts([['', 'Every kind'], ...cats.map(x => [x, x])], f.category)}</select>
        <select data-q="min_score" aria-label="Score" class="${INPUT}">${opts([[0, 'Any score'], [80, '80 and up'], [65, '65 and up'], [50, '50 and up']], f.min_score)}</select>
        <select data-q="sort" aria-label="Order" class="${INPUT}">${opts([['newest', 'Newest first'], ['oldest', 'Oldest first'], ['best', 'Best first'], ['worst', 'Weakest first'], ['added', 'Just added']], f.sort)}</select>
      </div>
      <div class="flex flex-wrap items-center gap-3 font-tech text-xs text-[#A2A2A6]"><span>${plural(S.total, 'photo')}</span><button type="button" data-a="stars" class="${f.favourite ? 'text-amber-300' : ''}">★ STARRED ONLY</button>${f.who_in ? `<button type="button" data-a="who-clear" class="text-crimson-hot">${esc(f.who_in)} ✕</button>` : ''}${f.event ? '<button type="button" data-a="event" data-id="" class="text-crimson-hot">ALL EVENTS ✕</button>' : ''}<button type="button" data-a="select-all" class="text-crimson-hot">SELECT THESE</button>${S.picked.size ? '<button type="button" data-a="select-none" class="text-crimson-hot">CLEAR</button>' : ''}</div>
      ${S.photos.length ? `<div class="grid grid-cols-3 sm:grid-cols-4 lg:grid-cols-6 gap-2">${S.photos.map(photoTile).join('')}</div>` : `<div class="hud-card rounded-xl p-6 text-sm text-[#A2A2A6]">${{ check: 'Nothing for you to decide.', discarded: 'Nothing has been set aside.', failed: 'Nothing failed.' }[f.status] || 'No photos here yet.'}</div>`}
      ${S.photos.length < S.total ? `<div class="text-center"><button type="button" data-a="more" class="${DIM}">SHOW MORE</button></div>` : ''}
      ${S.picked.size && !S.picking ? bulkBar() : ''}</div>`;
  }
  function photoTile(p) {
    const on = S.picked.has(p.id), n = on ? [...S.picked].indexOf(p.id) + 1 : 0;
    return `<div class="relative rounded-lg overflow-hidden border-2 ${on ? 'border-crimson-bright' : 'border-transparent'} bg-white/[0.04]">
      <button type="button" data-a="photo" data-id="${esc(p.id)}" class="block w-full aspect-square" aria-label="${esc(`${p.caption || p.category || 'Photo'}, ${p.event_name}, score ${p.score}`)}"><img src="${thumb(p.id)}" alt="" loading="lazy" class="w-full h-full object-cover"></button>
      ${p.kind === 'image' ? `<span class="absolute left-1 bottom-1 px-1.5 py-0.5 rounded bg-black/80 font-tech text-[10px] ${p.score >= 70 ? 'text-emerald-300' : p.score >= 45 ? 'text-white' : 'text-amber-300'}">${p.score}</span>` : `<span class="absolute left-1 bottom-1 px-1.5 py-0.5 rounded bg-black/80 font-tech text-[10px] text-white">VIDEO ${p.seconds || ''}s</span>`}
      ${p.favourite ? '<span class="absolute left-1 top-1 text-amber-300 text-sm">★</span>' : ''}${p.used ? '<span class="absolute right-1 bottom-1 px-1.5 py-0.5 rounded bg-black/80 font-tech text-[9px] text-[#A2A2A6]">USED</span>' : ''}
      <button type="button" data-a="select" data-id="${esc(p.id)}" aria-pressed="${on}" aria-label="Select" class="absolute right-1 top-1 w-7 h-7 rounded-full border ${on ? 'bg-crimson border-crimson-bright text-white' : 'bg-black/60 border-white/40 text-transparent'} font-tech text-xs">${on ? (S.picking ? n : '✓') : '·'}</button>
      ${p.status !== 'kept' && p.why ? `<div class="px-1.5 py-1 font-tech text-[10px] text-amber-300">${esc(p.why)}</div>` : ''}</div>`;
  }
  function bulkBar() {
    const st = S.filter.status;
    return `<div class="sticky ${S.opt.phone ? 'bottom-24' : 'bottom-4'} z-20 bg-[#080808] border border-crimson/25 shadow-2xl rounded-xl p-3 flex flex-wrap items-center gap-2"><span class="font-tech text-xs text-white mr-2">${S.picked.size} selected</span>
      ${st === 'discarded' ? `<button type="button" data-a="bulk-restore" class="${OKB}">BRING BACK</button>` : `${st === 'check' ? `<button type="button" data-a="bulk-restore" class="${OKB}">KEEP</button>` : `<button type="button" data-a="bulk-post" class="${RED}">MAKE A POST</button>`}<button type="button" data-a="bulk-label" class="${DIM}">LABEL</button><button type="button" data-a="bulk-star" class="${DIM}">★ STAR</button><button type="button" data-a="bulk-discard" class="${DIM}">SET ASIDE</button>`}
      ${can('manage') ? `<button type="button" data-a="bulk-erase" class="${DIM} text-crimson-hot">DELETE FOR GOOD</button>` : ''}</div>`;
  }

  // ---------- people ----------
  function peopleView() {
    const p = S.people;
    if (!p) return '<div class="p-8 text-center font-tech text-xs text-[#96969B]">Loading.</div>';
    return `<div class="space-y-4">
      <div class="hud-card rounded-xl p-4 space-y-3"><div class="${HEAD}">FIND THE SAME PERSON ACROSS PHOTOS</div>
        <p class="text-sm text-[#DCDCDF]">When this is on, Arthur keeps a face print for each clear face in new photos, on this computer only, so naming someone once labels them everywhere. These are children's faces: turn it on only if their guardians agreed. Turning it off deletes every face print. Names never go on posts or to any AI.</p>
        ${p.model ? `<button type="button" data-a="grouping" data-on="${p.grouping ? '' : '1'}" class="${p.grouping ? DIM : RED}">${p.grouping ? 'TURN OFF AND DELETE FACE PRINTS' : 'TURN ON'}</button>` : '<p class="font-tech text-xs text-amber-300">The face model isn\'t installed on this computer yet. Run: python -m app.identity.face_models</p>'}</div>
      ${p.groups.length ? `<div class="hud-card rounded-xl p-4 space-y-3"><div class="${HEAD}">WHO IS THIS?</div><div class="grid grid-cols-2 md:grid-cols-4 gap-3">${p.groups.map((g, i) => `<form data-form="name" data-i="${i}" class="space-y-2"><img src="${API}/people/face/${esc(g.cover)}" alt="A face to name" class="w-20 h-20 rounded-lg"><div class="font-tech text-[10px] text-[#96969B]">${plural(g.photos, 'photo')}</div><input name="name" maxlength="60" placeholder="Name" aria-label="Name" class="${INPUT}"></form>`).join('')}</div></div>` : ''}
      <div class="hud-card rounded-xl p-4 space-y-2"><div class="${HEAD}">PEOPLE IN THE LIBRARY</div>${p.named.length ? p.named.map(n => `<div class="flex items-center justify-between gap-2 py-1 border-b border-white/[0.06]"><button type="button" data-a="who" data-name="${esc(n.name)}" class="text-sm text-white">${esc(n.name)} <span class="font-tech text-[11px] text-[#96969B]">${n.photos}</span></button><button type="button" data-a="forget" data-name="${esc(n.name)}" class="font-tech text-[11px] text-crimson-hot">REMOVE NAME</button></div>`).join('') : '<p class="text-sm text-[#A2A2A6]">Nobody is named yet. You can also type names on any photo.</p>'}</div></div>`;
  }

  // ---------- setup: what is working ----------
  function setupView() {
    const o = S.o, p = o.pipeline;
    const row = (ok, t, says) => `<div class="flex gap-3 py-2.5 border-b border-white/[0.06]"><span class="shrink-0 mt-1.5 w-2 h-2 rounded-full ${ok ? 'bg-emerald-400' : 'bg-amber-400'}"></span><div class="min-w-0"><div class="text-sm font-bold text-white">${t}</div><div class="text-xs text-[#A2A2A6] break-words">${says}</div></div></div>`;
    const rows = [
      row(p.installed, 'Design pipeline', p.installed ? `Version ${esc(p.version)}. Every board carries the name ${esc(o.name)}.` : 'Not installed here, so posts get plain covers. Run: python -m tools.social_pipeline install (path to the zip)'),
      row(p.designer === 'ready', 'Claude designer', p.designer === 'ready' ? `Ready. ${p.designs_left} of ${p.designs_a_day} left today. It shares your Claude limits.` : `Off: ${esc(p.designer)}. The house designs work without it.`),
      row(o.claude_writes, 'Who writes the words', o.claude_writes ? 'A free model writes a quick version, then Claude improves it.' : 'A free model, or a plain template when none is free. Claude takes over when the Claude lane is on.'),
      row(o.sees, 'Photo describer', o.sees ? 'A model on your own computer describes and sorts every photo.' : 'Off, so photos are sorted by date, sharpness, light and faces only. It needs a local vision model (see the runbook). Photos are never sent to an online AI.'),
      row(o.faces_model, 'Face finder', o.faces_model ? 'The accurate model is installed.' : 'Using the basic one, which misses some faces. Install the better one with: python -m app.identity.face_models'),
      row(o.accounts.instagram, 'Instagram', o.accounts.instagram ? 'Connected. Approved posts go out by themselves.' : 'Not connected. An approved post becomes a job for a person, with the pictures and caption ready to copy.'),
      row(o.accounts.buffer, 'LinkedIn and X', o.accounts.buffer ? 'Connected.' : 'Not connected. Same as above: approved posts become a job.')
    ];
    if (o.space) rows.unshift(row(o.space.free_gb > 5, 'Photo drive', `${o.space.free_gb} GB free.${o.folder ? ` It is a normal folder you can open: ${esc(o.folder)}` : ''}${o.inboxes.length ? `. Files put in ${o.inboxes.map(esc).join(' or ')} are added by themselves.` : ''}`));
    return `<div class="hud-card rounded-xl p-4 max-w-3xl"><div class="${HEAD} mb-2">WHAT IS WORKING</div>${rows.join('')}</div>`;
  }

  // ---------- overlay ----------
  function show(html, wide) {
    if (!S.over) {
      S.over = document.createElement('div'); S.over.id = 'studio-overlay';
      S.over.addEventListener('click', onClick); S.over.addEventListener('submit', onSubmit); S.over.addEventListener('change', onChange);
      S.over.addEventListener('pointerdown', blurStart);
      document.body.appendChild(S.over);
    }
    S.over.className = 'fixed inset-0 z-50 bg-black/80 overflow-y-auto';
    S.over.innerHTML = `<div class="min-h-full flex items-start justify-center p-2 md:p-6"><div role="dialog" aria-modal="true" class="bg-[#080808] border border-crimson/25 shadow-2xl rounded-xl p-4 w-full ${wide ? 'max-w-6xl' : 'max-w-lg'}">${html}</div></div>`;
    icons();
  }
  function close() { if (S.over) { S.over.className = 'hidden'; S.over.innerHTML = ''; } S.open = null; S.blurring = false; draw(); }
  const top = (t, sub) => `<div class="flex justify-between items-start gap-3 mb-4"><div class="min-w-0"><div class="font-tech text-[11px] text-crimson-hot">${sub}</div><h2 class="font-hud text-sm font-bold text-white mt-0.5 break-words">${t}</h2></div><button type="button" data-a="close" aria-label="Close" class="p-1 text-[#96969B] hover:text-white">${icon('x', 'w-5 h-5')}</button></div>`;

  // ---------- one draft ----------
  function drawDraft(force) {
    const d = S.drafts.find(x => x.id === S.open.draft);
    if (!d) { close(); return; }
    const was = S.open.seen, now = JSON.stringify(d);
    if (!force && was === now) return;
    const hold = !force && (S.open.dirty || typing(S.over));       // keep what is being typed; the picture may still change
    S.open.seen = now; if (!hold) S.open.dirty = false;
    S.page = Math.min(S.page, Math.max(0, d.boards.length - 1));
    const ed = d.can_edit && can('draft'), ro = ed ? '' : 'readonly', making = d.stage === 'making';
    const field = (k, t, max) => `<label class="block"><span class="${LABEL}">${t}${d.written[k] === 'you' ? ' · yours' : ''}</span><input data-w="${k}" maxlength="${max}" value="${esc(d[k])}" ${ro} class="${INPUT}"></label>`;
    const limit = { instagram: 2200, linkedin: 2200, x: 280 }[d.channel];
    const checks = d.checks.map(c => `<li class="flex gap-2"><span class="${{ ok: 'text-emerald-300', look: 'text-amber-300', fix: 'text-crimson-hot' }[c.level]}">${{ ok: '✓', look: '!', fix: '✕' }[c.level]}</span><span>${esc(c.says)}</span></li>`).join('');
    const ratio = d.format === 'reel' ? 'aspect-[9/16]' : d.format === 'square' ? 'aspect-square' : 'aspect-[4/5]';
    const html = `${top(esc(d.headline || d.brief), `${esc(d.channel.toUpperCase())} · ${KIND[d.kind]} · <span class="${(STAGE[d.stage] || STAGE.ready)[1]}">${(STAGE[d.stage] || [d.stage])[0]}</span>`)}
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <div data-part="picture" class="space-y-3">
          <div class="relative ${ratio} max-h-[70vh] mx-auto rounded-lg overflow-hidden bg-white/[0.04] flex items-center justify-center">
            ${d.video ? `<video src="${board(d.video)}" controls playsinline poster="${board(d.boards[0])}" class="w-full h-full object-contain ${making ? 'opacity-40' : ''}"></video>` : d.boards.length ? `<img src="${board(d.boards[S.page])}" alt="Page ${S.page + 1}" class="w-full h-full object-contain ${making ? 'opacity-40' : ''}">` : ''}
            ${making ? `<span class="absolute px-3 py-2 rounded bg-black/80 font-tech text-xs text-white">${esc(d.step || 'Working')}</span>` : !d.boards.length ? `<span class="p-4 font-tech text-xs text-amber-300">${esc(d.problem || 'No picture')}</span>` : ''}
          </div>
          ${d.boards.length > 1 ? `<div class="flex gap-1.5 overflow-x-auto scrollbar-thin">${d.boards.map((b, i) => `<button type="button" data-a="page" data-i="${i}" aria-label="Page ${i + 1}" class="shrink-0 rounded border-2 ${i === S.page ? 'border-crimson-bright' : 'border-transparent'}"><img src="${board(b)}" alt="" class="h-16 rounded"></button>`).join('')}</div>` : ''}
          ${d.boards.length ? `<div class="flex flex-wrap gap-3 font-tech text-xs"><a href="${board(d.video || d.boards[S.page])}" download="${esc(`${d.id}-${S.page + 1}`)}" class="text-crimson-hot">SAVE THIS ${d.video ? 'VIDEO' : 'PICTURE'}</a>${d.boards.length > 1 ? '<button type="button" data-a="save-all" class="text-crimson-hot">SAVE ALL</button>' : ''}<span class="text-[#96969B]">Design: ${esc(d.made_with || 'none yet')}</span></div>` : ''}
          ${checks ? `<ul class="space-y-1 text-xs text-[#DCDCDF]">${checks}</ul>` : ''}
          ${d.note ? `<p class="text-xs text-amber-300">${esc(d.note)}</p>` : ''}
        </div>
        <form data-form="draft" class="space-y-3">
          ${field('headline', 'Headline: the one thing to read', 70)}${field('second', 'Second line', 110)}${field('detail', 'Date, place or number (BIG | small)', 70)}${field('slug', 'Small line at the edge', 60)}
          <label class="block"><span class="${LABEL}">Caption${d.written_by ? ` · by ${esc(d.written_by)}` : ''} · <span data-count>${d.caption.length}</span>/${limit}</span><textarea data-w="caption" rows="6" maxlength="2200" ${ro} class="${INPUT}">${esc(d.caption)}</textarea></label>
          ${d.slides.length ? `<details><summary class="font-tech text-xs text-crimson-hot cursor-pointer">Words on the inside pages</summary><div class="space-y-2 mt-2">${d.slides.map((s, i) => `<input data-slide="${i}" maxlength="70" value="${esc(s.words)}" ${ro} placeholder="Page ${i + 2}: no words" aria-label="Words on page ${i + 2}" class="${INPUT}">`).join('')}</div></details>` : ''}
          <div><span class="${LABEL}">Photos, in order</span><div class="flex gap-1.5 overflow-x-auto scrollbar-thin">${d.photos.map(p => `<span class="relative shrink-0"><img src="${can('draft') ? thumb(p) : ''}" alt="" class="h-14 rounded">${ed ? `<button type="button" data-a="photo-out" data-id="${esc(p)}" aria-label="Take this photo out" class="absolute -top-1 -right-1 w-5 h-5 rounded-full bg-crimson text-white text-xs">✕</button>` : ''}</span>`).join('') || '<span class="text-xs text-[#96969B]">No photos: words only.</span>'}</div>
            ${ed ? `<div class="flex flex-wrap gap-3 mt-2 font-tech text-xs"><button type="button" data-a="pick-for-draft" class="text-crimson-hot">CHOOSE PHOTOS</button></div>` : ''}
            ${d.left_out.length ? `<details class="mt-1 font-tech text-[11px] text-[#96969B]"><summary class="cursor-pointer">Why not others?</summary>${Object.entries(d.left_out.reduce((m, x) => { m[x.why] = (m[x.why] || 0) + 1; return m; }, {})).map(([w, n]) => `<div>${n}: ${esc(w)}</div>`).join('')}</details>` : ''}</div>
          <div class="grid grid-cols-2 gap-3">
            <label class="block"><span class="${LABEL}">Background</span><select data-w="ground" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['dark', 'Dark'], ['red', 'Red']], d.ground)}</select></label>
            <label class="block"><span class="${LABEL}">Design</span><select data-w="layout" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['', 'Arthur chooses'], ...S.o.pipeline.layouts.map(l => [l, l])], d.layout)}</select></label>
            ${d.kind !== 'reel' ? `<label class="block"><span class="${LABEL}">Shape</span><select data-w="format" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['post', 'Tall 4:5'], ['square', 'Square']], d.format)}</select></label>` : ''}
            <label class="block"><span class="${LABEL}">Goes to</span><select data-w="channel" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['instagram', 'Instagram'], ['linkedin', 'LinkedIn'], ['x', 'X']], d.channel)}</select></label>
            <label class="block col-span-2"><span class="${LABEL}">When (IST). Empty means as soon as it is approved</span><input data-w="post_at" type="datetime-local" value="${localIst(d.post_at)}" ${ed ? '' : 'disabled'} class="${INPUT}"></label>
          </div>
          <div data-part="buttons" class="flex flex-wrap gap-2 pt-2 border-t border-white/10">
            ${ed ? `<button type="submit" class="${DIM}">SAVE</button><button type="button" data-a="another" class="${DIM}" ${making ? 'disabled' : ''}>ANOTHER DESIGN</button>${d.kind === 'single' && S.o.pipeline.designer === 'ready' ? `<button type="button" data-a="claude" class="${DIM}" ${making || !S.o.pipeline.designs_left ? 'disabled' : ''}>CLAUDE DESIGN (${S.o.pipeline.designs_left})</button>` : ''}<button type="button" data-a="send" class="${RED}" ${d.stage === 'making' || d.stage === 'failed' ? 'disabled' : ''}>SEND FOR APPROVAL</button>` : ''}
            ${d.can_approve ? `<button type="button" data-a="approve" data-id="${esc(d.id)}" class="${OKB}">APPROVE</button><button type="button" data-a="reject" data-id="${esc(d.id)}" class="${DIM}">REJECT</button>` : ''}
            ${!d.can_edit && can('draft') && !['posted', 'to post'].includes(d.stage) ? `<button type="button" data-a="back" class="${DIM}">TAKE BACK TO CHANGE</button>` : ''}
            ${can('draft') && d.can_edit ? `<button type="button" data-a="bin" class="${DIM} text-crimson-hot">DELETE</button>` : ''}
          </div>
        </form>
      </div>`;
    if (!hold) { show(html, true); return; }
    const fresh = document.createElement('div'); fresh.innerHTML = html;
    fresh.querySelectorAll('[data-part]').forEach(n => { const old = S.over.querySelector(`[data-part="${n.dataset.part}"]`); if (old) old.replaceWith(n); });
    icons();
  }
  function openDraft(id) { S.open = { draft: id }; S.page = 0; drawDraft(true); }
  function put(d) { const i = S.drafts.findIndex(x => x.id === d.id); if (i < 0) S.drafts.unshift(d); else S.drafts[i] = d; }
  function changes() {
    const d = S.drafts.find(x => x.id === S.open.draft), out = {};
    S.over.querySelectorAll('[data-w]').forEach(e => {
      const k = e.dataset.w; let v = e.value;
      if (k === 'post_at') { if (v !== localIst(d.post_at)) out[k] = v ? v + ':00+05:30' : ''; return; }
      if (v !== (d[k] || '')) out[k] = v;
    });
    const words = [...S.over.querySelectorAll('[data-slide]')].map(e => ({ words: e.value }));
    if (words.some((w, i) => w.words !== d.slides[i].words)) out.slides = words;
    return out;
  }
  async function save(extra) {
    const id = S.open.draft, c = Object.assign(changes(), extra || {});
    if (!Object.keys(c).length) return S.drafts.find(x => x.id === id);
    const d = await call('/drafts/' + id, c); put(d); drawDraft(true); again(); return d;
  }
  async function act(verb) {
    const j = await call(`/drafts/${S.open.draft}/${verb}`, {});
    if (j.said) toast(j.said, 'ok');
    if (j.id) { put(j); drawDraft(true); }
    again(); return j;
  }

  // ---------- one photo ----------
  async function openPhoto(id) {
    try { S.open = { photo: await call('/photos/' + id) }; S.blurring = false; S.showSafe = false; drawPhoto(); } catch (e) { oops(e); }
  }
  function drawPhoto() {
    const p = S.open.photo, evs = S.events.map(e => [e.id, `${e.name} · ${day(e.day)}`]), i = S.photos.findIndex(x => x.id === p.id), video = p.kind !== 'image';
    const src = video ? thumb(p.id) : `${API}/photos/${p.id}/${S.showSafe && p.faces ? 'safe' : 'work'}?v=${p.faces}`;
    show(`${top(esc(p.event_name || 'Photo'), `${esc(day(p.taken))}${p.taken ? ' · ' + esc(p.taken.slice(11, 16)) : ''} · date from ${esc(p.taken_from || 'nothing')}`)}
      <div class="grid grid-cols-1 lg:grid-cols-[3fr_2fr] gap-5">
        <div class="space-y-2"><div data-frame class="relative w-fit mx-auto touch-none select-none"><img src="${src}" alt="${esc(p.caption || p.category)}" draggable="false" class="max-h-[70vh] rounded-lg">${S.blurring ? '<span class="absolute inset-0 border-2 border-dashed border-crimson-bright cursor-crosshair"></span>' : ''}</div>
          <div class="flex flex-wrap items-center gap-2"><button type="button" data-a="step" data-by="-1" class="${DIM}" ${i > 0 ? '' : 'disabled'}>PREVIOUS</button><button type="button" data-a="step" data-by="1" class="${DIM}" ${i >= 0 && i < S.photos.length - 1 ? '' : 'disabled'}>NEXT</button>
            ${video ? '' : `<button type="button" data-a="blur" class="${DIM}">${S.blurring ? 'DRAG A BOX OVER THE FACE' : 'HIDE A FACE'}</button>${p.faces ? `<button type="button" data-a="safe" class="${DIM}">${S.showSafe ? 'SHOW THE ORIGINAL' : 'SHOW AS POSTED'}</button>` : ''}`}</div></div>
        <form data-form="photo" class="space-y-3">
          ${video ? '<p class="text-xs text-[#A2A2A6]">Video clips are kept and labelled. Posts are made from photos for now.</p>' : `<div class="flex items-baseline gap-3"><span class="font-hud text-3xl text-white">${p.score}</span><span class="text-xs text-[#A2A2A6]">out of 100${p.reasons.length ? ': ' + p.reasons.map(esc).join(', ') : ''}</span></div>
          <p class="text-xs text-[#DCDCDF]">${p.faces ? `${plural(p.faces, 'face')} found. ${p.face_state === 'allowed' ? 'Permission is recorded, so they may show.' : 'Blurred on every post.'}` : 'No faces found.'}${p.status !== 'kept' && p.why ? ` <span class="text-amber-300">${esc(p.why)}.</span>` : ''}</p>`}
          <label class="block"><span class="${LABEL}">Event</span><select name="event" class="${INPUT}">${opts(evs, p.event)}</select></label>
          <div class="grid grid-cols-2 gap-3"><label class="block"><span class="${LABEL}">Day</span><input name="day" type="date" value="${esc((p.taken || '').slice(0, 10))}" class="${INPUT}"></label><label class="block"><span class="${LABEL}">Kind</span><input name="category" list="st-cats" value="${esc(p.category)}" class="${INPUT}"><datalist id="st-cats">${S.o.categories.map(c => `<option value="${esc(c)}">`).join('')}</datalist></label></div>
          <label class="block"><span class="${LABEL}">Tags, separated by commas</span><input name="tags" value="${esc(p.tags.join(', '))}" class="${INPUT}"></label>
          <label class="block"><span class="${LABEL}">People, separated by commas. Never shown on posts</span><input name="people" value="${esc(p.people.join(', '))}" ${can('manage') ? '' : 'readonly'} class="${INPUT}"></label>
          <label class="block"><span class="${LABEL}">What is happening</span><textarea name="caption" rows="2" maxlength="400" class="${INPUT}">${esc(p.caption)}</textarea></label>
          <div class="font-tech text-[10px] text-[#96969B] break-words">${p.width}×${p.height}${p.look.camera ? ' · ' + esc(p.look.camera) : ''} · was ${esc(p.name)}<br>${esc(p.file)}</div>
          <div class="flex flex-wrap gap-2 pt-2 border-t border-white/10"><button type="submit" class="${RED}">SAVE LABELS</button><button type="button" data-a="star" class="${DIM} ${p.favourite ? 'text-amber-300' : ''}">★ ${p.favourite ? 'STARRED' : 'STAR'}</button>
            ${p.status === 'kept' ? `<button type="button" data-a="one-discard" class="${DIM}">SET ASIDE</button>` : `<button type="button" data-a="one-restore" class="${OKB}">KEEP IT</button>${p.status === 'check' ? `<button type="button" data-a="one-discard" class="${DIM}">SET ASIDE</button>` : ''}`}
            ${can('manage') && p.faces ? (p.face_state === 'allowed' ? '' : `<button type="button" data-a="allow-photo" class="${DIM}">FACES MAY SHOW</button>`) : ''}
            ${can('manage') && p.faces ? `<button type="button" data-a="no-faces" class="${DIM}">NOT FACES</button>` : ''}</div>
        </form></div>`, true);
  }
  async function reloadPhoto() { const id = S.open.photo.id; S.open.photo = await call('/photos/' + id); drawPhoto(); refresh(); }
  function blurStart(e) {
    const frame = e.target.closest('[data-frame]');
    if (!S.blurring || !frame) return;
    e.preventDefault();
    const r = frame.getBoundingClientRect(), x0 = (e.clientX - r.left) / r.width, y0 = (e.clientY - r.top) / r.height;
    const box = document.createElement('span'); box.className = 'absolute border-2 border-crimson-bright bg-crimson/25'; frame.appendChild(box);
    let b = [x0, y0, 0, 0];
    const move = ev => {
      const x = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)), y = Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height));
      b = [Math.min(x0, x), Math.min(y0, y), Math.abs(x - x0), Math.abs(y - y0)];
      box.style.cssText = `left:${b[0] * 100}%;top:${b[1] * 100}%;width:${b[2] * 100}%;height:${b[3] * 100}%`;
    };
    const end = async () => {
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', end); window.removeEventListener('pointercancel', end);
      if (b[2] < 0.005 || b[3] < 0.005) { box.remove(); return; }
      S.blurring = false; S.showSafe = true;
      try { await call(`/photos/${S.open.photo.id}/blur`, { box: b }); toast('Hidden on every post.', 'ok'); await reloadPhoto(); } catch (x) { oops(x); drawPhoto(); }
    };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', end); window.addEventListener('pointercancel', end);
  }

  // ---------- small dialogs ----------
  function ask(title, text, yes, danger) {
    return new Promise(done => {
      const box = document.createElement('div'); box.className = 'fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-4';
      box.innerHTML = `<div role="alertdialog" aria-modal="true" class="bg-[#080808] border border-crimson/25 shadow-2xl rounded-xl p-5 max-w-md space-y-4"><h2 class="font-hud text-sm text-white">${esc(title)}</h2><p class="text-sm text-[#DCDCDF]">${esc(text)}</p><div class="flex justify-end gap-2"><button type="button" data-n class="${DIM}">CANCEL</button><button type="button" data-y class="${danger ? RED : OKB}">${esc(yes)}</button></div></div>`;
      const end = v => { box.remove(); done(v); };
      box.querySelector('[data-n]').onclick = () => end(false); box.querySelector('[data-y]').onclick = () => end(true);
      document.body.appendChild(box); box.querySelector('[data-n]').focus();
    });
  }
  function eventDialog() {
    const e = S.events.find(x => x.id === S.filter.event); if (!e) return;
    S.open = { event: e.id };
    show(`${top('Edit event', plural(e.photos, 'photo'))}<form data-form="event" class="space-y-3">
      <label class="block"><span class="${LABEL}">Name</span><input name="name" maxlength="80" required value="${esc(e.name)}" class="${INPUT}"></label><label class="block"><span class="${LABEL}">Day</span><input name="day" type="date" required value="${esc(e.day)}" class="${INPUT}"></label>
      <button type="submit" class="${RED}">SAVE</button></form>
      ${S.events.length > 1 ? `<form data-form="merge" class="space-y-2 mt-5 pt-4 border-t border-white/10"><label class="block"><span class="${LABEL}">Same event as another one? Move all its photos there</span><select name="into" class="${INPUT}">${opts(S.events.filter(x => x.id !== e.id).map(x => [x.id, `${x.name} · ${day(x.day)}`]), '')}</select></label><button type="submit" class="${DIM}">MERGE</button></form>` : ''}
      ${can('manage') ? `<div class="mt-5 pt-4 border-t border-white/10 space-y-2"><div class="${HEAD}">FACES ON POSTS</div>${e.faces_allowed.length ? `<p class="text-sm text-[#DCDCDF]">Faces from this event may show on: ${esc(e.faces_allowed.join(', '))}.</p><button type="button" data-a="faces-off" class="${DIM} text-crimson-hot">WITHDRAW PERMISSION</button>` : `<p class="text-sm text-[#DCDCDF]">Faces are blurred. Allow them only when you hold a signed form for every child in these photos.</p><form data-form="faces" class="space-y-2"><div class="flex flex-wrap gap-4 font-tech text-xs text-white">${['social', 'website', 'press'].map(s => `<label class="flex items-center gap-2"><input type="checkbox" name="scope" value="${s}">${s}</label>`).join('')}</div><label class="flex items-start gap-2 text-xs text-white"><input type="checkbox" name="sure" class="mt-0.5">We hold signed permission for everyone in this event's photos.</label><button type="submit" class="${DIM}">ALLOW FACES</button></form>`}</div>` : ''}`);
  }
  function labelDialog() {
    S.open = { label: true };
    show(`${top('Label photos', plural(S.picked.size, 'photo'))}<form data-form="bulk" class="space-y-3"><label class="block"><span class="${LABEL}">Move to event</span><select name="event" class="${INPUT}">${opts([['', 'Leave as it is'], ...S.events.map(e => [e.id, `${e.name} · ${day(e.day)}`])], '')}</select></label><label class="block"><span class="${LABEL}">Add tags, separated by commas</span><input name="tags" class="${INPUT}"></label><label class="block"><span class="${LABEL}">Kind</span><select name="category" class="${INPUT}">${opts([['', 'Leave as it is'], ...S.o.categories.map(c => [c, c])], '')}</select></label><button type="submit" class="${RED}">SAVE</button></form>`);
  }

  // ---------- uploading ----------
  async function startUpload(files) {
    const list = files.filter(f => f && !/^(\.|~\$)|^(thumbs\.db|desktop\.ini)$/i.test(f.name)); if (!list.length) return;
    const u = S.up, d = S.drop;
    if (d.event === 'new' && !d.name.trim()) { toast('Give the new event a name first.', 'warn'); return; }
    try {
      const b = await call('/batches', d.event === 'new' ? { event_name: d.name, day: d.day } : { event: d.event });
      if (!u.running) Object.assign(u, { queue: [], total: 0, done: 0, bytes: 0, sent: 0, same: 0, failed: [], seen: false });
      list.forEach(f => u.queue.push({ file: f, batch: b.id })); u.total += list.length; u.bytes += list.reduce((n, f) => n + f.size, 0);
      if (d.event === 'new') S.drop = { event: '', name: '', day: '' };
      for (let i = u.running; i < 3; i++) lane();
      draw(true); again();
    } catch (e) { oops(e); }
  }
  async function lane() {
    const u = S.up; u.running++;
    let item;
    while ((item = u.queue.shift())) {
      let last = 'the connection dropped';
      for (let tries = 0; tries < 3; tries++) {
        try {
          const j = await sendOne(item, n => { u.sent += n; });
          if (j.status === 'already here') u.same++; else if (j.status === 'zip') u.same += j['already here'];
          last = ''; break;
        } catch (e) { last = e.message; if (e.final) break; await new Promise(r => setTimeout(r, 1500 * (tries + 1))); }
      }
      if (last) u.failed.push({ name: item.file.name, why: last, file: item.stopped ? null : item.file, batch: item.batch });
      u.done++; clearTimeout(S.headTimer); S.headTimer = setTimeout(drawHead, 300);
    }
    u.running--;
    if (!u.running) refresh();
  }
  function sendOne(item, progress) {
    return new Promise((ok, no) => {
      const x = new XMLHttpRequest(), f = item.file; let sent = 0;
      const back = (m, final) => { progress(-sent); no(Object.assign(new Error(m), { final })); };
      x.open('PUT', `${API}/upload?${new URLSearchParams({ batch: item.batch, name: f.name, modified: f.lastModified || 0 })}`);
      x.setRequestHeader('X-CSRF', S.opt.csrf());
      x.upload.onprogress = e => { progress(e.loaded - sent); sent = e.loaded; };
      x.onerror = () => back('the connection dropped'); x.onabort = () => back('stopped', true);
      x.onload = () => {
        let j = {}; try { j = JSON.parse(x.responseText); } catch (_) { /* not JSON: an error page */ }
        if (x.status === 200) { progress(f.size - sent); ok(j); } else back(typeof j.detail === 'string' ? j.detail.replace(f.name + ': ', '') : `error ${x.status}`, x.status >= 400 && x.status < 500 && x.status !== 408);
      };
      x.send(f);
    });
  }
  async function filesFrom(dt) {
    const roots = [...dt.items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    if (!roots.length) return [...dt.files];
    const out = [];
    const walk = async e => {
      if (e.isFile) { out.push(await new Promise((a, b) => e.file(a, b))); return; }
      const r = e.createReader(); let part;
      do { part = await new Promise((a, b) => r.readEntries(a, b)); for (const c of part) await walk(c); } while (part.length);
    };
    for (const e of roots) await walk(e);
    return out;
  }

  // ---------- what the buttons do ----------
  const ids = () => [...S.picked];
  async function bulk(verb, extra, said) {
    const j = await call(`/photos/${verb}`, Object.assign({ ids: ids() }, extra)); S.picked.clear();
    toast(said || plural(j.changed, 'photo') + ' changed.' + (j.already_posted ? ' Some were already posted: take those posts down.' : ''), 'ok'); await refresh(true);
  }
  function goPick(target, chosen) { S.picking = target; S.picked = new Set(chosen || []); S.filter.status = 'kept'; S.tab = 'photos'; if (S.over) { S.over.className = 'hidden'; S.over.innerHTML = ''; } S.open = null; refresh(true); window.scrollTo(0, 0); }
  const setFilter = async f => { Object.assign(S.filter, f); S.photos = []; try { await loadPhotos(); } catch (e) { oops(e); } draw(true); };
  const DO = {
    tab: b => { S.tab = b.dataset.tab; if (S.tab !== 'photos') { S.picking = null; S.picked.clear(); } draw(true); refresh(true); },
    close: () => close(),
    kind: b => { S.form.kind = b.dataset.kind; draw(true); },
    'pick-for-form': () => goPick('form', S.form.photos), 'pick-clear': () => { S.form.photos = []; draw(true); },
    'pick-for-draft': async () => { const id = S.open.draft; await save(); goPick(id, S.drafts.find(d => d.id === id).photos); },
    'pick-cancel': () => { const t = S.picking; S.picking = null; S.picked.clear(); S.tab = t === 'form' ? 'create' : 'posts'; draw(true); if (t !== 'form') openDraft(t); },
    'pick-done': async () => {
      const t = S.picking, got = ids(); S.picking = null; S.picked.clear();
      if (t === 'form') { S.form.photos = got; S.tab = 'create'; draw(true); return; }
      S.tab = 'posts'; put(await call('/drafts/' + t, { photos: got })); draw(true); openDraft(t); again();
    },
    'open-draft': b => openDraft(b.dataset.id), page: b => { S.page = Number(b.dataset.i); S.open.seen = ''; drawDraft(); },
    'save-all': () => { const d = S.drafts.find(x => x.id === S.open.draft); d.boards.forEach((b, i) => setTimeout(() => { const a = document.createElement('a'); a.href = board(b); a.download = `${d.id}-${i + 1}.jpg`; a.click(); }, i * 400)); },
    'photo-out': b => save({ photos: S.drafts.find(d => d.id === S.open.draft).photos.filter(p => p !== b.dataset.id) }),
    another: async () => { await save(); await act('another'); }, claude: async () => { await save(); await act('design'); },
    send: async () => { const d = await save(); if (d && d.stage === 'making') { toast('Saved. It is being drawn again: look at it, then send it.', 'warn'); return; } await act('submit'); refresh(); },
    back: () => act('back'), bin: async () => { if (await ask('Delete this draft?', 'The pictures go too. Your photos stay in the library.', 'DELETE', true)) { await act('delete'); close(); refresh(true); } },
    approve: b => decide(b.dataset.id, 'approve'), reject: b => decide(b.dataset.id, 'reject'),
    status: b => { S.picked.clear(); setFilter({ status: b.dataset.status }); }, event: b => setFilter({ event: S.filter.event === b.dataset.id ? '' : b.dataset.id }),
    stars: () => setFilter({ favourite: !S.filter.favourite }), who: b => { S.tab = 'photos'; S.filter.who_in = b.dataset.name; refresh(true); }, 'who-clear': () => setFilter({ who_in: '' }),
    more: async () => { await loadPhotos(true); draw(true); },
    select: b => { const i = b.dataset.id; if (S.picked.has(i)) S.picked.delete(i); else if (S.picking && S.picked.size >= 24) { toast('24 photos is the most for one post.', 'warn'); return; } else S.picked.add(i); draw(true); },
    'select-all': () => { S.photos.slice(0, S.picking ? 24 : undefined).forEach(p => S.picked.add(p.id)); draw(true); }, 'select-none': () => { S.picked.clear(); draw(true); },
    photo: b => S.picking ? DO.select(b) : openPhoto(b.dataset.id),
    'event-edit': eventDialog, 'event-post': () => { S.form.event = S.filter.event; S.form.photos = []; S.form.kind = 'dump'; S.tab = 'create'; draw(true); },
    'bulk-post': () => { S.form.photos = ids().slice(0, 24); if (S.form.photos.length > 5) S.form.kind = 'dump'; S.picked.clear(); S.tab = 'create'; draw(true); },
    'bulk-label': labelDialog, 'bulk-star': () => bulk('edit', { favourite: true }, 'Starred.'), 'bulk-discard': () => bulk('discard', {}, 'Set aside. They are deleted after 30 days unless you bring them back.'), 'bulk-restore': () => bulk('restore', {}, 'Kept.'),
    'bulk-erase': async () => { if (await ask(`Delete ${plural(S.picked.size, 'photo')} for good?`, 'Every copy goes, and any unposted picture showing them is pulled back and made again. This cannot be undone.', 'DELETE FOR GOOD', true)) await bulk('erase', { confirm: true }); },
    step: b => { const i = S.photos.findIndex(x => x.id === S.open.photo.id) + Number(b.dataset.by); if (S.photos[i]) openPhoto(S.photos[i].id); },
    blur: () => { S.blurring = !S.blurring; S.showSafe = false; drawPhoto(); }, safe: () => { S.showSafe = !S.showSafe; drawPhoto(); },
    star: async () => { await call('/photos/edit', { ids: [S.open.photo.id], favourite: !S.open.photo.favourite }); await reloadPhoto(); },
    'one-discard': async () => { await call('/photos/discard', { ids: [S.open.photo.id] }); toast('Set aside.', 'ok'); await nextPhoto(); }, 'one-restore': async () => { await call('/photos/restore', { ids: [S.open.photo.id] }); toast('Kept.', 'ok'); await nextPhoto(); },
    'allow-photo': async () => { if (await ask('Let the faces in this photo show?', 'Only if you hold signed permission for every child in it, for social media.', 'WE HOLD PERMISSION')) { await call('/faces', { photo: S.open.photo.id, allow: true, scopes: ['social'], confirm: true }); await reloadPhoto(); } },
    'no-faces': async () => { if (await ask('Are there really no faces?', 'The photo will be posted without any blur.', 'NO FACES HERE', true)) { await call(`/photos/${S.open.photo.id}/blur`, { clear: true }); await reloadPhoto(); } },
    'faces-off': async () => { const j = await call('/faces', { event: S.open.event, allow: false }); toast(`Withdrawn. ${j.pulled_back} pulled back.${j.already_posted ? ` ${j.already_posted} already posted: take ${j.already_posted === 1 ? 'it' : 'them'} down.` : ''}`, 'warn'); close(); refresh(true); },
    grouping: async b => { await call('/people/switch', { on: !!b.dataset.on }); refresh(true); },
    forget: async b => { if (await ask(`Remove the name ${b.dataset.name}?`, 'It comes off every photo, and their face print is deleted. The photos stay.', 'REMOVE', true)) { await call('/people/forget', { name: b.dataset.name }); refresh(true); } },
    pause: async b => { await call('/pause', { on: !!b.dataset.on }); refresh(); },
    'up-stop': () => { S.up.queue.forEach(i => S.up.failed.push({ name: i.file.name, why: 'stopped', file: i.file, batch: i.batch })); S.up.done += S.up.queue.length; S.up.queue = []; draw(); },
    'up-clear': () => { Object.assign(S.up, { failed: [], seen: true }); draw(); },
    'up-retry': () => { const u = S.up, l = u.failed.filter(f => f.file); Object.assign(u, { failed: u.failed.filter(f => !f.file), total: u.running ? u.total + l.length : l.length, done: u.running ? u.done : 0, bytes: (u.running ? u.bytes : 0) + l.reduce((n, f) => n + f.file.size, 0), sent: u.running ? u.sent : 0, seen: false }); l.forEach(f => u.queue.push(f)); for (let i = u.running; i < 3; i++) lane(); draw(); }
  };
  async function nextPhoto() {
    const i = S.photos.findIndex(x => x.id === S.open.photo.id), n = S.photos[i + 1] || S.photos[i - 1];
    S.photos.splice(i, 1);
    if (n) await openPhoto(n.id); else close();
    refresh();
  }
  async function decide(id, verb) {
    const d = S.drafts.find(x => x.id === id); if (!d) return;
    if (verb === 'reject' && !await ask('Reject this post?', 'It stays in the studio, so it can be changed and sent again.', 'REJECT', true)) return;
    await S.opt.decide(d.request, verb); if (S.open) S.open.seen = ''; await refresh(true);
  }
  function onClick(e) {
    const b = e.target.closest('[data-a]');
    if (!b) return;
    e.preventDefault();
    const go = DO[b.dataset.a]; if (!go || b.dataset.busy) return;
    const r = go(b);
    if (r && r.then) { b.dataset.busy = '1'; r.catch(oops).finally(() => { delete b.dataset.busy; }); }
  }
  const list = v => String(v || '').split(',').map(x => x.trim()).filter(Boolean);
  const FORMS = {
    create: async () => {
      const f = S.form, body = { kind: f.kind, brief: f.brief, event: f.event, channel: f.channel, headline: f.headline, caption: f.caption };
      if (f.photos.length) body.photos = f.photos; else if (Number(f.count)) body.count = Number(f.count);
      const d = await call('/drafts', body); put(d); Object.assign(f, { brief: '', photos: [], headline: '', caption: '' }); draw(true); openDraft(d.id); again();
    },
    draft: async () => { await save(); toast('Saved.', 'ok'); },
    photo: async form => {
      const p = S.open.photo, g = new FormData(form), out = { ids: [p.id] };
      if (g.get('event') && g.get('event') !== p.event) out.event = g.get('event');
      if (g.get('day') && g.get('day') !== (p.taken || '').slice(0, 10)) out.day = g.get('day');
      if (g.get('category') !== p.category) out.category = g.get('category');
      if (g.get('caption') !== p.caption) out.caption = g.get('caption');
      if (g.get('tags') !== p.tags.join(', ')) out.tags = list(g.get('tags'));
      if (can('manage') && g.get('people') !== p.people.join(', ')) out.people = list(g.get('people'));
      await call('/photos/edit', out); toast('Saved. The labels are in the photo file too.', 'ok'); await reloadPhoto();
    },
    bulk: async form => { const g = new FormData(form), out = {}; if (g.get('event')) out.event = g.get('event'); if (g.get('category')) out.category = g.get('category'); if (list(g.get('tags')).length) out.add_tags = list(g.get('tags')); if (Object.keys(out).length) await bulk('edit', out); close(); },
    event: async form => { const g = new FormData(form); await call('/events/' + S.open.event, { name: g.get('name'), day: g.get('day') }); close(); refresh(true); },
    merge: async form => { const into = new FormData(form).get('into'); if (!await ask('Merge these events?', 'All the photos move to the other event. Its permission for faces then applies to them.', 'MERGE')) return; await call(`/events/${S.open.event}/merge`, { into }); S.filter.event = into; close(); refresh(true); },
    faces: async form => { const g = new FormData(form); if (!g.get('sure')) { toast('Tick the box to confirm you hold the forms.', 'warn'); return; } await call('/faces', { event: S.open.event, allow: true, scopes: g.getAll('scope'), confirm: true }); toast('Recorded.', 'ok'); close(); refresh(true); },
    name: async form => { const g = S.people.groups[+form.dataset.i], name = new FormData(form).get('name'); if (!String(name).trim()) return; await call('/people/name', { faces: g.faces, name }); document.activeElement.blur(); refresh(true); }
  };
  function onSubmit(e) { e.preventDefault(); const f = e.target, k = f.dataset.form; if (!FORMS[k] || f.dataset.busy) return; f.dataset.busy = '1'; FORMS[k](f).catch(oops).finally(() => { delete f.dataset.busy; }); }
  function onChange(e) {
    const t = e.target;
    if (t.hasAttribute('data-files')) { startUpload([...t.files]); t.value = ''; return; }
    if (t.dataset.f) { S.form[t.dataset.f] = t.value; return; }
    if (t.dataset.d) { S.drop[t.dataset.d] = t.value; if (t.dataset.d === 'event') { t.blur(); draw(true); } return; }
    if (t.dataset.q) { t.blur(); setFilter({ [t.dataset.q]: t.dataset.q === 'min_score' ? Number(t.value) : t.value }); }
  }
  function onInput(e) {
    const t = e.target;
    if (t.dataset.f) S.form[t.dataset.f] = t.value;
    if (t.dataset.d) S.drop[t.dataset.d] = t.value;
  }

  // ---------- into the page ----------
  function mount(root, opt) {
    S.opt = Object.assign({ login: '/login?next=/api/v1/ui' }, opt);
    if (!S.el) {
      S.el = document.createElement('div'); S.el.className = 'space-y-4'; S.el.id = 'social-studio';
      S.head = document.createElement('div'); S.body = document.createElement('div'); S.el.append(S.head, S.body);
      S.el.addEventListener('click', onClick); S.el.addEventListener('submit', onSubmit); S.el.addEventListener('change', onChange); S.el.addEventListener('input', onInput);
      S.el.addEventListener('dragover', e => { if (S.tab === 'photos' && !S.picking) { e.preventDefault(); const z = S.el.querySelector('[data-dropzone]'); if (z) z.style.outline = '2px solid #FF1F2D'; } });
      S.el.addEventListener('dragleave', () => { const z = S.el.querySelector('[data-dropzone]'); if (z) z.style.outline = ''; });
      S.el.addEventListener('drop', async e => { if (S.tab !== 'photos' || S.picking) return; e.preventDefault(); const z = S.el.querySelector('[data-dropzone]'); if (z) z.style.outline = ''; try { startUpload(await filesFrom(e.dataTransfer)); } catch (x) { oops(x); } });
      document.addEventListener('input', e => { if (S.over && S.over.contains(e.target)) { if (S.open) S.open.dirty = true; const c = S.over.querySelector('[data-count]'); if (c && e.target.dataset.w === 'caption') c.textContent = e.target.value.length; } });
      document.addEventListener('keydown', e => { if (e.key === 'Escape' && S.open && !typing(S.over)) close(); });
      window.addEventListener('beforeunload', e => { if (S.up.running) e.preventDefault(); });
    }
    if (S.el.parentNode !== root) { root.innerHTML = ''; root.appendChild(S.el); drawHead(); if (!S.drawn) drawBody(true); }
    refresh();
  }
  window.SocialStudio = { mount, isOpen: () => !!S.open };
})();
