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
  // Our own plain names for the pipeline's designs; one it adds later shows under the name it gives itself.
  const DESIGN = { torn: 'Torn print', column: 'Side column', strips: 'Cut strips', arch: 'Arch', table: 'Prints on a table', notice: 'Notice sheet', poster: 'One-ink poster', film: 'Film strip', letter: 'Letter', tag: 'Luggage tag', page: 'Front page', plain: 'Plain cover' };
  const STANDING = { approved: ['KEPT', 'text-emerald-300'], rejected: ['DROPPED', 'text-crimson-hot'], unreviewed: ['NOT REVIEWED', 'text-amber-300'], unresolved: ['NOT SURE', 'text-amber-300'], experimental: ['BREAKS NEWER RULES', 'text-[#96969B]'] };
  const ABOUT = [['', 'The whole picture'], ['design', 'This design itself'], ['density:less', 'Too crowded'], ['density:more', 'Too empty'], ['headline:bigger', 'Headline too small'], ['headline:smaller', 'Headline too big'], ['photo:sharper', 'Photo not sharp'], ['photo:crop', 'Photo cropped badly']];
  const LESSON = { 'density:less': 'Less on the picture', 'density:more': 'Fuller pictures', 'headline:bigger': 'Bigger headlines', 'headline:smaller': 'Smaller headlines', 'photo:sharper': 'Only sharp photos', 'photo:crop': 'More care with cropping' };
  const SURE = { rule: ['ALWAYS', 'text-emerald-300'], pattern: ['SEVERAL POSTS AGREE', 'text-emerald-300'], hint: ['A HINT SO FAR', 'text-[#A2A2A6]'], conflict: ['YOU SAID BOTH', 'text-amber-300'] };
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
    own: { files: [], title: '', caption: '', channel: 'instagram', post_at: '', left: 0 }, schedule: [], moving: '',
    designs: null, review: {}, compare: 0, open: null, page: 0, blurring: false, showSafe: false, timer: null, loadedAt: 0, seq: 0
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
  const kind = d => d.own ? { single: 'PICTURE', dump: 'PICTURES', reel: 'VIDEO' }[d.kind] : KIND[d.kind];
  const maker = by => by.charAt(0).toUpperCase() + by.slice(1).replace(/_/g, ' ');
  const OWN_TYPES = 'image/png,image/jpeg,image/webp,.heic,.heif,video/mp4,video/quicktime,.mp4,.mov';
  const icon = (n, c = 'w-4 h-4') => `<i data-lucide="${n}" class="${c}"></i>`;
  const icons = () => { if (window.lucide) window.lucide.createIcons(); };
  const opts = (list, value) => list.map(([v, t]) => `<option value="${esc(v)}" ${String(v) === String(value) ? 'selected' : ''}>${esc(t)}</option>`).join('');

  async function call(path, body, method, again) {
    const send = body !== undefined;
    const r = await fetch(API + path, { method: method || (send ? 'POST' : 'GET'), credentials: 'same-origin', cache: 'no-store',
      headers: send ? { 'Content-Type': 'application/json', 'X-CSRF': S.opt.csrf() } : {}, body: send ? JSON.stringify(body) : undefined });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) location.href = S.opt.login;
    if (r.status === 428 && !again && S.opt.confirm) { await S.opt.confirm(); return call(path, body, method, true); }
    if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : 'That did not go through.');
    return j;
  }
  const designName = k => DESIGN[k] || (k ? k[0].toUpperCase() + k.slice(1) : '');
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
      if (S.tab === 'schedule') jobs.push(call('/schedule').then(j => { S.schedule = j.posts; }));
      if (S.tab === 'setup') jobs.push(call('/designs').then(j => { S.designs = j; }));
      if (can('draft') && S.tab === 'people') jobs.push(call('/people').then(j => { S.people = j; }));
      if (S.tab === 'designs') jobs.push(call('/designs').then(j => { S.designs = j; }));
      await Promise.all(jobs);
      if (seq !== S.seq) return;
      S.problem = '';
    } catch (e) { S.problem = e.message; }
    if (!can('draft') && ['create', 'photos', 'people'].includes(S.tab)) S.tab = can('upload') ? 'upload' : 'posts';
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
    const busy = S.up.running || (S.o && S.o.progress && S.o.progress.counts.waiting && !S.o.progress.paused) || S.drafts.some(d => d.stage === 'making' || d.from_chat || (d.options && d.options.left));
    if (busy) S.timer = setTimeout(() => { if (S.el && S.el.isConnected) refresh(); else again(); }, 2500);
  }
  const typing = box => { const a = document.activeElement; return a && box && box.contains(a) && ['INPUT', 'TEXTAREA', 'SELECT'].includes(a.tagName) && a.type !== 'checkbox' && a.type !== 'file'; };

  // ---------- frame ----------
  function tabs() {
    const t = [];
    if (can('draft')) t.push(['create', 'CREATE'], ['photos', 'PHOTOS']);
    if (can('upload')) t.splice(can('draft') ? 1 : 0, 0, ['upload', 'UPLOAD A DESIGN']);
    t.push(['posts', 'POSTS'], ['schedule', 'SCHEDULE'], ['grid', 'GRID'], ['designs', 'DESIGNS']);
    if (can('manage')) t.push(['people', 'PEOPLE']);
    t.push(['setup', 'SETUP']);
    return t;
  }
  function draw(force) { drawHead(); drawBody(force); }
  function drawHead() {
    if (!S.head) return;
    const n = { posts: S.drafts.filter(d => ['waiting', 'ready', 'changes', 'failed'].includes(d.stage)).length, photos: S.o && S.o.progress ? S.o.progress.counts.check : 0 };
    const bar = S.head.querySelector('[role="tablist"]'), left = bar ? bar.scrollLeft : 0;
    S.head.innerHTML = `<div class="flex gap-1.5 overflow-x-auto scrollbar-thin pb-1" role="tablist">${tabs().map(([k, t]) => `<button type="button" role="tab" aria-selected="${S.tab === k}" data-a="tab" data-tab="${k}" class="shrink-0 px-3 py-1.5 rounded-lg font-hud text-[10px] tracking-widest border ${S.tab === k ? 'bg-crimson/25 border-crimson-bright text-white' : 'bg-white/[0.03] border-white/10 text-[#96969B]'}">${t}${n[k] ? ` <span class="text-crimson-hot">${n[k]}</span>` : ''}</button>`).join('')}</div>${progressBar()}`;
    const now = S.head.firstElementChild, on = now.querySelector('[aria-selected="true"]');
    now.scrollLeft = left;                                         // on a phone the tabs are wider than the screen: show the open one
    if (on) {
      const a = on.getBoundingClientRect(), b = now.getBoundingClientRect();
      if (a.left < b.left || a.right > b.right) now.scrollLeft += a.left - b.left - (b.width - a.width) / 2;
    }
    icons();
  }
  function drawBody(force) {
    if (!S.body || (!force && typing(S.body))) return;
    const views = { create: createView, upload: uploadView, schedule: scheduleView, photos: photosView, posts: postsView, grid: gridView, designs: designsView, people: peopleView, setup: setupView };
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

  // ---------- a design of your own (ADR-0034) ----------
  const pickFiles = (words, attr, tone) => `<label class="${tone} cursor-pointer inline-block">${words}<input type="file" ${attr} multiple accept="${OWN_TYPES}" class="hidden"></label>`;
  function uploadView() {
    const f = S.own, limit = { instagram: 2200, linkedin: 2200, x: 280 }[f.channel];
    const mine = S.drafts.filter(d => d.own && d.mine && d.can_edit).slice(0, 6);
    return `<div class="grid grid-cols-1 xl:grid-cols-[3fr_2fr] gap-4">
      <form data-form="own" data-ownzone class="hud-card rounded-xl p-4 space-y-4">
        <div><div class="${HEAD}">UPLOAD A DESIGN</div><p class="text-sm text-[#DCDCDF] mt-1">Made it yourself? Add it here. It goes out as it is, once it is approved.</p></div>
        ${f.files.length ? `<div class="flex flex-wrap gap-3">${f.files.map((x, i) => `<div class="w-24 space-y-1"><div class="relative h-28 rounded-lg overflow-hidden bg-white/[0.04] border border-white/10 flex items-center justify-center">${x.kind === 'image' ? `<img src="${x.url}" alt="${esc(x.name)}" class="w-full h-full object-contain">` : `<span class="text-white">${icon('film')}</span>`}${f.files.length > 1 ? `<span class="absolute left-1 top-1 px-1.5 py-0.5 rounded bg-black/80 font-tech text-[10px] text-white">${i + 1}</span>` : ''}<button type="button" data-a="own-out" data-i="${i}" aria-label="Take out ${esc(x.name)}" class="absolute right-1 top-1 w-6 h-6 rounded-full bg-crimson text-white text-xs">✕</button></div>${f.files.length > 1 ? `<div class="flex justify-between font-tech text-xs text-crimson-hot"><button type="button" data-a="own-move" data-i="${i}" data-by="-1" aria-label="Earlier" ${i ? '' : 'disabled'} class="px-2 disabled:opacity-40">←</button><button type="button" data-a="own-move" data-i="${i}" data-by="1" aria-label="Later" ${i < f.files.length - 1 ? '' : 'disabled'} class="px-2 disabled:opacity-40">→</button></div>` : ''}</div>`).join('')}</div>` : ''}
        <div class="rounded-xl border-2 border-dashed border-white/20 p-4 text-center space-y-2">${f.left ? `<p class="text-sm text-white">Adding ${plural(f.left, 'file')}.</p>` : pickFiles(f.files.length ? 'ADD MORE' : 'CHOOSE FILES', 'data-own', f.files.length ? DIM : RED)}<p class="font-tech text-[11px] text-[#96969B]">Up to 10 pictures (PNG or JPG, 1080 × 1350 is best) or one video (MP4, 1080 × 1920).</p></div>
        <label class="block"><span class="${LABEL}">Name of the post. Only the team sees this</span><input data-o="title" maxlength="70" required value="${esc(f.title)}" placeholder="Kite day poster" class="${INPUT}"></label>
        <label class="block"><span class="${LABEL}">Caption · up to ${limit} characters</span><textarea data-o="caption" rows="5" maxlength="2200" class="${INPUT}">${esc(f.caption)}</textarea></label>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label class="block"><span class="${LABEL}">Where it goes</span><select data-o="channel" class="${INPUT}">${opts([['instagram', 'Instagram'], ['linkedin', 'LinkedIn'], ['x', 'X']], f.channel)}</select></label>
          <label class="block"><span class="${LABEL}">When (IST). Empty means as soon as it is approved</span><input data-o="post_at" type="datetime-local" value="${esc(f.post_at)}" class="${INPUT}"></label>
        </div>
        <button type="submit" class="${RED}" ${f.files.length && !f.left ? '' : 'disabled'}>SEE IT, THEN SEND</button>
      </form>
      <div class="hud-card rounded-xl p-4 space-y-3"><div class="${HEAD}">NOT SENT YET</div>${mine.length ? mine.map(draftRow).join('') : '<p class="text-sm text-[#A2A2A6]">Nothing waiting. What you upload shows up here until you send it for approval.</p>'}</div>
    </div>`;
  }
  async function ownUpload(files) {
    const got = [];
    for (const [i, f] of files.entries()) {
      S.own.left = files.length - i; drawBody();
      try { got.push(Object.assign(await ownFile(f), { url: URL.createObjectURL(f) })); } catch (e) { oops(e); }
    }
    S.own.left = 0;
    return got;
  }
  async function ownFile(f, again) {
    const r = await fetch(`${API}/own/upload?${new URLSearchParams({ name: f.name })}`, { method: 'PUT', credentials: 'same-origin', headers: { 'X-CSRF': S.opt.csrf() }, body: f });
    const j = await r.json().catch(() => ({}));
    if (r.status === 428 && !again && S.opt.confirm) { await S.opt.confirm(); return ownFile(f, true); }
    if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `${f.name} was not added.`);
    return j;
  }
  async function addOwn(files) { if (!files.length || S.own.left) return; S.own.files.push(...await ownUpload(files)); draw(true); }

  // ---------- schedule: every post that is coming, whoever made it ----------
  function scheduleView() {
    const l = S.schedule, days = [];
    const tag = { ready: ['NOT SENT YET', 'text-white'], waiting: STAGE.waiting, planned: ['APPROVED', 'text-emerald-300'] };
    l.forEach(p => { const k = p.at ? new Date(p.at).toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long', timeZone: IST }) : 'AS SOON AS IT IS APPROVED'; if (!days.length || days[days.length - 1][0] !== k) days.push([k, []]); days[days.length - 1][1].push(p); });
    const row = p => {
      const d = S.drafts.find(x => x.id === p.draft), pic = d && d.boards[0] ? board(d.boards[0]) : p.media[0] ? `/dashboard/media/${encodeURIComponent(p.media[0])}` : '';
      return `<div class="hud-card rounded-xl p-3 space-y-2"><div class="flex items-center gap-3">
        <span class="w-14 shrink-0 font-hud text-xs text-white">${p.at ? new Date(p.at).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: IST }) : 'SOON'}</span>
        ${pic ? `<img src="${pic}" alt="" loading="lazy" class="w-12 h-14 object-cover rounded shrink-0">` : `<span class="w-12 h-14 rounded bg-white/[0.06] flex items-center justify-center text-[#96969B] shrink-0">${icon('image')}</span>`}
        <div class="min-w-0 flex-1"><div class="text-sm font-bold text-white truncate">${esc(p.title)}</div><div class="font-tech text-[10px] text-[#A2A2A6]">${esc(p.channel.toUpperCase())} · ${p.by === 'arthur' ? 'MADE BY ARTHUR' : `DESIGNED BY ${esc(maker(p.by).toUpperCase())}`}</div><div class="font-tech text-[10px] ${tag[p.stage][1]}">${tag[p.stage][0]}</div></div>
        <div class="flex flex-wrap justify-end gap-2 shrink-0">${p.draft ? `<button type="button" data-a="open-draft" data-id="${esc(p.draft)}" class="${DIM}">OPEN</button>` : ''}${p.can_move ? `<button type="button" data-a="moving" data-id="${esc(p.request)}" aria-expanded="${S.moving === p.request}" class="${DIM}">CHANGE TIME</button>` : ''}</div></div>
        ${p.can_move && S.moving === p.request ? moveForm(p.request, p.at) : ''}</div>`;
    };
    return `<div class="max-w-3xl mx-auto space-y-6"><p class="text-sm text-[#A2A2A6]">Every post that is coming, made by Arthur or by your team. Times are IST.</p>${days.map(([k, ps]) => `<section class="space-y-3"><h2 class="${HEAD}">${esc(k.toUpperCase())}</h2>${ps.map(row).join('')}</section>`).join('') || '<div class="hud-card rounded-xl p-6 text-sm text-[#A2A2A6]">Nothing is planned yet.</div>'}</div>`;
  }
  const moveForm = (rid, when) => `<form data-form="move" data-id="${esc(rid)}" class="flex flex-wrap items-end gap-2"><label class="block"><span class="${LABEL}">Goes out (IST)</span><input name="at" type="datetime-local" value="${localIst(when)}" class="${INPUT}"></label><button type="submit" class="${RED}">MOVE IT</button><button type="button" data-a="move-now" data-id="${esc(rid)}" class="${DIM}">AS SOON AS POSSIBLE</button></form>`;
  async function moveTo(rid, when) {
    const j = await call(`/posts/${encodeURIComponent(rid)}/when`, { at: when });
    S.moving = ''; toast(j.said, 'ok'); if (S.open) S.open.seen = ''; await refresh(true); if (S.open && S.open.draft) drawDraft(true);
  }

  // ---------- posts ----------
  function postsView() {
    const groups = [['TO FINISH', ['making', 'ready', 'failed', 'changes', 'blocked', 'rejected']], ['WAITING FOR APPROVAL', ['waiting']], ['APPROVED', ['approved', 'planned', 'to post', 'posted']]];
    const card = d => `<div class="hud-card rounded-xl p-3 space-y-2">
      <button type="button" data-a="open-draft" data-id="${esc(d.id)}" class="block w-full text-left space-y-2">
        <div class="aspect-[4/5] rounded-lg overflow-hidden bg-white/[0.04] flex items-center justify-center text-center">${d.boards.length ? `<img src="${board(d.boards[0])}" alt="${esc(d.headline)}" loading="lazy" class="w-full h-full object-cover ${d.stage === 'making' ? 'opacity-40' : ''}">` : `<span class="p-3 font-tech text-xs text-[#96969B]">${esc(d.stage === 'failed' ? d.problem : d.step || 'No picture yet')}</span>`}</div>
        <div class="flex justify-between gap-2 font-tech text-[10px]"><span class="text-crimson-hot">${esc(d.channel.toUpperCase())} · ${kind(d)}${d.boards.length > 1 ? ` · ${d.boards.length}` : ''}${d.own ? ` · BY ${esc(maker(d.maker).toUpperCase())}` : ''}</span><span class="${(STAGE[d.stage] || STAGE.ready)[1]}">${(STAGE[d.stage] || [d.stage])[0]}</span></div>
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
    const same = l.filter((d, i) => i && d.ground && l[i - 1].ground === d.ground).length;
    return `<div class="max-w-xl mx-auto space-y-3">${same ? `<p class="text-sm text-amber-300">Dark and red should take turns. ${same === 1 ? 'One post has' : same + ' posts have'} the same background as the one before. Change it under Background in the post.</p>` : ''}<p class="text-sm text-[#A2A2A6]">Your next posts as they would sit together on ${S.o.handle ? esc('@' + S.o.handle.replace(/^@/, '')) : 'the profile'}, newest first. Only posts made here are shown.</p>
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

  // ---------- designs: which ones to keep, and what has been learned ----------
  function lessonText(l) {
    const [kind, name] = l.about.split(/:(.*)/s), no = l.stance === 'avoid';
    if (LESSON[l.about]) return (no ? 'Not: ' : '') + LESSON[l.about];
    if (kind === 'layout') return `${designName(name)}: ${l.stance === 'undecided' ? 'use it or not?' : no ? (l.status === 'rule' ? 'never use it' : 'use it less') : 'use it more'}`;
    if (kind === 'direction') { const d = S.designs.directions.find(x => x.number === name.padStart(2, '0')); return `Board ${name}${d ? ' (' + d.name.toLowerCase() + ')' : ''}: ${l.stance === 'undecided' ? 'keep it or not?' : no ? 'dropped' : 'liked'}`; }
    return `${name || l.about}: ${l.stance === 'undecided' ? 'more or less?' : no ? 'less of this' : 'more of this'}`;
  }
  function designsView() {
    const g = S.designs, teach = can('teach');
    if (!g) return '<div class="p-8 text-center font-tech text-xs text-[#96969B]">Loading.</div>';
    if (!g.layouts.length) return `<div class="hud-card rounded-xl p-6 text-sm text-[#A2A2A6]">${S.o.pipeline.installed ? 'The installed design pipeline is an older one that can\'t say which designs you like. Install version 1.9 or newer.' : 'The design pipeline isn\'t installed on this computer yet. Setup shows how.'}</div>`;
    const missing = g.layouts.filter(x => !x.board).length, seen = g.layouts.filter(x => x.status !== 'unreviewed').length;
    const from = S.drafts.find(d => d.stage === 'ready' && d.can_edit && d.photos.length >= 3) || S.drafts.find(d => d.stage === 'ready' && d.can_edit), busy = S.drafts.find(d => d.options && d.options.left);
    const card = x => { const st = STANDING[x.status] || [x.status.toUpperCase(), 'text-white']; return `<div class="hud-card rounded-xl p-3 space-y-2">
      ${x.board ? `<button type="button" data-a="open-draft" data-id="${esc(x.draft)}" class="block w-full aspect-[4/5] rounded-lg overflow-hidden bg-white/[0.04]"><img src="${board(x.board)}" alt="A post in the ${esc(designName(x.name))} design" loading="lazy" class="w-full h-full object-cover"></button>` : '<div class="aspect-[4/5] rounded-lg bg-white/[0.04] flex items-center justify-center p-3 text-center font-tech text-xs text-[#96969B]">Not drawn yet</div>'}
      <div class="text-sm font-bold text-white">${esc(designName(x.name))}</div>
      <div class="flex justify-between gap-2 font-tech text-[10px]"><span class="${st[1]}">${st[0]}</span><span class="text-[#96969B]">${x.uses ? plural(x.uses, 'post') : ''}</span></div>
      ${teach ? `<div class="flex gap-2"><button type="button" data-a="judge" data-id="${esc(x.id)}" data-keep="1" class="flex-1 ${x.status === 'approved' ? OKB : DIM}" ${x.status === 'approved' ? 'disabled' : ''}>KEEP</button><button type="button" data-a="judge" data-id="${esc(x.id)}" class="flex-1 ${DIM}" ${x.status === 'rejected' ? 'disabled' : ''}>DROP</button></div>` : ''}</div>`; };
    const lesson = l => { const s = SURE[l.status] || SURE.hint; return `<div class="py-2.5 border-b border-white/[0.06] space-y-1"><div class="flex justify-between gap-3"><span class="text-sm font-bold text-white">${esc(lessonText(l))}</span><span class="shrink-0 font-tech text-[10px] ${s[1]}">${s[0]}</span></div>
      ${l.said.slice(-1).map(q => `<div class="text-xs text-[#A2A2A6] break-words">${esc(q.date)}: “${esc(q.words)}”</div>`).join('')}
      ${l.status === 'conflict' ? (teach ? `<div class="flex flex-wrap items-center gap-2 pt-1"><span class="text-xs text-amber-300">Until you pick one, neither is used.</span><button type="button" data-a="settle" data-about="${esc(l.about)}" data-keep="1" class="${DIM}">YES, DO THIS</button><button type="button" data-a="settle" data-about="${esc(l.about)}" class="${DIM}">NO, DON'T</button></div>` : '<div class="text-xs text-amber-300">The founder has to pick one. Until then, neither is used.</div>') : ''}</div>`; };
    const old = g.directions.filter(x => Number(x.number) <= 32), kept = g.directions.filter(x => x.status === 'approved');
    return `<div class="space-y-4">
      <div class="hud-card rounded-xl p-4 flex flex-wrap items-center justify-between gap-3"><div class="min-w-0"><div class="${HEAD}">THE ${g.layouts.length} DESIGNS</div><p class="text-sm text-[#DCDCDF] mt-1">${seen === g.layouts.length ? 'You have reviewed all of them.' : `You have reviewed ${seen} of ${g.layouts.length}.`} A dropped design is never picked again. A kept one is picked more often.</p></div>
        ${busy ? `<span class="font-tech text-xs text-sky-300">Drawing them: ${busy.options.left} to go</span>` : missing && can('draft') ? (from ? `<button type="button" data-a="draw-all" data-id="${esc(from.id)}" class="${RED}">DRAW THE MISSING ${missing}</button>` : `<button type="button" data-a="tab" data-tab="create" class="${RED}">MAKE A POST FIRST</button>`) : ''}</div>
      <div class="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-6 gap-3">${g.layouts.map(card).join('')}</div>
      <div class="hud-card rounded-xl p-4"><div class="${HEAD} mb-1">WHAT IT HAS LEARNED</div>${g.lessons.length ? g.lessons.map(lesson).join('') : '<p class="text-sm text-[#A2A2A6]">Nothing yet. Review a post, or keep and drop designs above, and it shows up here with your own words.</p>'}</div>
      ${old.length ? `<div class="hud-card rounded-xl p-4 space-y-3"><div class="${HEAD}">THE NUMBERED BOARDS FROM DECEMBER</div>
        <p class="text-sm text-[#DCDCDF]">You kept about a fifth of boards 1 to 32, but never said which. ${kept.length ? `Kept so far: ${kept.map(x => esc(`${Number(x.number)} ${x.name.toLowerCase()}`)).join(', ')}.` : 'Open review.html on your computer and type their numbers here.'}</p>
        ${teach ? `<form data-form="numbers" class="flex flex-wrap gap-2"><input name="numbers" inputmode="numeric" placeholder="3, 13, 14" aria-label="Numbers of the boards you keep" class="${INPUT} flex-1 min-w-0"><button type="submit" class="${RED}">KEEP THESE</button></form>` : ''}
        <details class="font-tech text-xs text-[#A2A2A6]"><summary class="cursor-pointer text-crimson-hot">See all ${g.directions.length}</summary><div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-4 gap-y-1 mt-2">${g.directions.map(x => { const st = STANDING[x.status] || [x.status, '']; return `<div class="flex justify-between gap-2"><span class="text-white">${Number(x.number)} ${esc(x.name.toLowerCase())}</span><span class="${st[1]}">${st[0]}</span></div>`; }).join('')}</div></details></div>` : ''}</div>`;
  }

  // ---------- setup: what is ready, and what going live still needs ----------
  function setupView() {
    const o = S.o, p = o.pipeline, all = S.designs ? S.designs.layouts : [], judged = all.filter(x => x.status !== 'unreviewed').length;
    const row = ([ok, t, says]) => `<div class="flex gap-3 py-2.5 border-b border-white/[0.06]"><span class="shrink-0 mt-1.5 w-2 h-2 rounded-full ${ok ? 'bg-emerald-400' : 'bg-amber-400'}"></span><div class="min-w-0"><div class="text-sm font-bold text-white">${t}<span class="sr-only">${ok ? ': ready' : ': not ready'}</span></div><div class="text-xs text-[#A2A2A6] break-words">${says}</div></div></div>`;
    const need = [
      [p.installed, 'Design pipeline', p.installed ? `Version ${esc(p.version)}, with ${plural(p.layouts.length, 'design')}. Every post carries the name ${esc(o.name)}.` : 'Not installed here, so posts get plain covers. Run: python -m tools.social_pipeline install (path to the zip)'],
      [!p.installed || o.browser, 'Browser that draws the posts', !p.installed ? 'Checked once the pipeline is installed.' : o.browser ? 'Found.' : 'Not found. Install Google Chrome on this computer, or set CHROME to its path.'],
      [!!o.handle, 'Instagram name', o.handle ? `@${esc(o.handle.replace(/^@/, ''))}` : 'Not set. Put INSTAGRAM_HANDLE in .env.'],
      [o.accounts.instagram, 'Instagram account', o.accounts.instagram ? 'Connected. Approved pictures and photo dumps go out by themselves. Reels need a sound, so a person posts those unless trending audio is set up.' : 'Not connected. Until it is, an approved post becomes a job for a person, with the pictures and caption ready to copy.'],
      [!!o.public, 'Public web address', o.public ? 'Set, so Instagram can fetch the pictures.' : 'Instagram fetches each picture from a public https address. Set PUBLIC_BASE_URL and MEDIA_LINK_SECRET in .env. Not needed for posting by hand.'],
      [!o.paused, 'Posting switched on', o.paused ? 'Posting is paused. Say "resume" to Arthur.' : 'Not paused. Nothing goes out without an approval.']
    ];
    if (o.progress) need.splice(2, 0,
      [o.progress.counts.kept > 0, 'Photos', o.progress.counts.kept ? `${plural(o.progress.counts.kept, 'photo')} ready to use.` : 'None yet. Add them under Photos.'],
      [o.events_cleared > 0, 'Permission to show faces', o.events_cleared ? `Recorded for ${plural(o.events_cleared, 'event')}. Faces from any other event are blurred.` : 'None recorded, so every face is blurred. When you hold the signed forms for an event, open it under Photos, then Edit event.']);
    if (all.length) need.splice(2, 0, [judged === all.length, 'Your verdict on the designs', judged === all.length ? 'All reviewed.' : `${judged} of ${all.length} reviewed. Keep or drop them under Designs.`]);
    const extra = [
      [p.designer === 'ready', 'Claude designer', p.designer === 'ready' ? `Ready. ${p.designs_left} of ${p.designs_a_day} left today. It shares your Claude limits.` : `Off: ${esc(p.designer)}. The ready-made designs work without it.`],
      [o.claude_writes, 'Who writes the words', o.claude_writes ? 'A free model writes a quick version, then Claude improves it.' : 'A free model, or a plain template when none is free. Claude takes over when the Claude lane is on.'],
      [o.accounts.buffer, 'LinkedIn and X', o.accounts.buffer ? 'Connected.' : 'Not connected, so approved posts for them become a job for a person.'],
      [o.sees, 'Photo describer', o.sees ? 'A model on your own computer describes and sorts every photo.' : 'Off, so photos are sorted by date, sharpness, light and faces only. It needs a local vision model (see the runbook). Photos are never sent to an online AI.'],
      [o.faces_model, 'Face finder', o.faces_model ? 'The accurate model is installed.' : 'Using the basic one, which misses some faces. Install the better one with: python -m app.identity.face_models']
    ];
    if (o.space) extra.unshift([o.space.free_gb > 5, 'Photo drive', `${o.space.free_gb} GB free.${o.folder ? ` It is a normal folder you can open: ${esc(o.folder)}` : ''}${o.inboxes.length ? `. Files put in ${o.inboxes.map(esc).join(' or ')} are added by themselves.` : ''}`]);
    const left = need.filter(r => !r[0]).length;
    return `<div class="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start"><div class="hud-card rounded-xl p-4"><div class="${HEAD}">TO GO LIVE</div><p class="text-sm text-[#DCDCDF] mt-1 mb-2">${left ? `${left} of ${need.length} still to do.` : 'Everything is ready.'}</p>${need.map(row).join('')}</div>
      <div class="hud-card rounded-xl p-4"><div class="${HEAD} mb-2">MAKES IT BETTER</div>${extra.map(row).join('')}</div></div>`;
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
  // partly: only the picture, the buttons and the sections below them. What is typed in the fields stays.
  function drawDraft(force, partly) {
    const d = S.drafts.find(x => x.id === S.open.draft);
    if (!d) { close(); return; }
    const was = S.open.seen, now = JSON.stringify(d);
    if (!force && !partly && was === now) return;
    const hold = partly || (!force && (S.open.dirty || typing(S.over)));       // keep what is being typed; the picture may still change
    S.open.seen = now; if (!hold) S.open.dirty = false;
    S.page = Math.min(S.page, Math.max(0, d.boards.length - 1));
    const ed = d.can_edit && d.mine, ro = ed ? '' : 'readonly', making = d.stage === 'making';
    const field = (k, t, max) => `<label class="block"><span class="${LABEL}">${t}${d.written[k] === 'you' && !d.own ? ' · yours' : ''}</span><input data-w="${k}" maxlength="${max}" value="${esc(d[k])}" ${ro} class="${INPUT}"></label>`;
    const limit = { instagram: 2200, linkedin: 2200, x: 280 }[d.channel];
    const checks = d.checks.map(c => `<li class="flex gap-2"><span class="${{ ok: 'text-emerald-300', look: 'text-amber-300', fix: 'text-crimson-hot' }[c.level]}">${{ ok: '✓', look: '!', fix: '✕' }[c.level]}</span><span>${esc(c.says)}</span></li>`).join('');
    const ratio = d.format === 'reel' ? 'aspect-[9/16]' : d.format === 'square' ? 'aspect-square' : 'aspect-[4/5]';
    const shape = d.own ? 'min-h-[16rem]' : ratio, when = d.can_move ? '' : `<label class="block col-span-2"><span class="${LABEL}">When (IST). Empty means as soon as it is approved</span><input data-w="post_at" type="datetime-local" value="${localIst(d.post_at)}" ${ed ? '' : 'disabled'} class="${INPUT}"></label>`;
    const goes = `<label class="block"><span class="${LABEL}">Goes to</span><select data-w="channel" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['instagram', 'Instagram'], ['linkedin', 'LinkedIn'], ['x', 'X']], d.channel)}</select></label>`;
    const html = `${top(esc(d.headline || d.brief), `${esc(d.channel.toUpperCase())} · ${kind(d)}${d.own ? ` · DESIGNED BY ${esc(maker(d.maker).toUpperCase())}` : ''} · <span class="${(STAGE[d.stage] || STAGE.ready)[1]}">${(STAGE[d.stage] || [d.stage])[0]}</span>`)}
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <div data-part="picture" class="space-y-3">
          <div class="relative ${shape} max-h-[70vh] mx-auto rounded-lg overflow-hidden bg-white/[0.04] flex items-center justify-center">
            ${d.video ? `<video src="${board(d.video)}" controls playsinline poster="${board(d.boards[0])}" class="w-full h-full object-contain ${making ? 'opacity-40' : ''}"></video>` : d.boards.length ? `<img src="${board(d.boards[S.page])}" alt="Page ${S.page + 1}" class="w-full h-full object-contain ${making ? 'opacity-40' : ''}">` : ''}
            ${making ? `<span class="absolute px-3 py-2 rounded bg-black/80 font-tech text-xs text-white">${esc(d.step || 'Working')}</span>` : !d.boards.length ? `<span class="p-4 font-tech text-xs text-amber-300">${esc(d.problem || 'No picture')}</span>` : ''}
          </div>
          ${d.boards.length > 1 ? `<div class="flex gap-1.5 overflow-x-auto scrollbar-thin">${d.boards.map((b, i) => `<button type="button" data-a="page" data-i="${i}" aria-label="Page ${i + 1}" class="shrink-0 rounded border-2 ${i === S.page ? 'border-crimson-bright' : 'border-transparent'}"><img src="${board(b)}" alt="" class="h-16 rounded"></button>`).join('')}</div>` : ''}
          ${d.boards.length ? `<div class="flex flex-wrap gap-3 font-tech text-xs"><a href="${board(d.video || d.boards[S.page])}" download="${esc(`${d.id}-${S.page + 1}`)}" class="text-crimson-hot">SAVE THIS ${d.video ? 'VIDEO' : 'PICTURE'}</a>${d.boards.length > 1 ? '<button type="button" data-a="save-all" class="text-crimson-hot">SAVE ALL</button>' : ''}${d.own ? '' : `<span class="text-[#96969B]">Design: ${esc(designName(d.made_with) || 'none yet')}</span>`}</div>` : ''}
          ${d.own ? facesPart(d) : whyLine(d)}
          ${checks ? `<ul class="space-y-1 text-xs text-[#DCDCDF]">${checks}</ul>` : ''}
          ${d.note ? `<p class="text-xs text-amber-300">${esc(d.note)}</p>` : ''}
        </div>
        <div class="space-y-4"><form data-form="draft" class="space-y-3">
          ${d.own ? field('headline', 'Name of the post. Only the team sees this', 70) : `${field('headline', 'Headline: the one thing to read', 70)}${field('second', 'Second line', 110)}${field('detail', 'Date, place or number (BIG | small)', 70)}${field('slug', 'Small line at the edge', 60)}`}
          <label class="block"><span class="${LABEL}">Caption${d.written_by ? ` · by ${esc(d.written_by)}` : ''} · <span data-count>${d.caption.length}</span>/${limit}</span><textarea data-w="caption" rows="6" maxlength="2200" ${ro} class="${INPUT}">${esc(d.caption)}</textarea></label>
          ${d.own ? `${ed ? `<div>${pickFiles('ADD A NEW VERSION', 'data-own-new', DIM)}<p class="text-xs text-[#96969B] mt-1">It takes the place of what is here now.</p></div>` : ''}<div class="grid grid-cols-2 gap-3">${goes}${when}</div>` : `${d.slides.length ? `<details><summary class="font-tech text-xs text-crimson-hot cursor-pointer">Words on the inside pages</summary><div class="space-y-2 mt-2">${d.slides.map((s, i) => `<input data-slide="${i}" maxlength="70" value="${esc(s.words)}" ${ro} placeholder="Page ${i + 2}: no words" aria-label="Words on page ${i + 2}" class="${INPUT}">`).join('')}</div></details>` : ''}
          <div><span class="${LABEL}">Photos, in order</span><div class="flex gap-1.5 overflow-x-auto scrollbar-thin">${d.photos.map(p => `<span class="relative shrink-0"><img src="${can('draft') ? thumb(p) : ''}" alt="" class="h-14 rounded">${ed ? `<button type="button" data-a="photo-out" data-id="${esc(p)}" aria-label="Take this photo out" class="absolute -top-1 -right-1 w-5 h-5 rounded-full bg-crimson text-white text-xs">✕</button>` : ''}</span>`).join('') || '<span class="text-xs text-[#96969B]">No photos: words only.</span>'}</div>
            ${ed ? `<div class="flex flex-wrap gap-3 mt-2 font-tech text-xs"><button type="button" data-a="pick-for-draft" class="text-crimson-hot">CHOOSE PHOTOS</button></div>` : ''}
            ${d.left_out.length ? `<details class="mt-1 font-tech text-[11px] text-[#96969B]"><summary class="cursor-pointer">Why not others?</summary>${Object.entries(d.left_out.reduce((m, x) => { m[x.why] = (m[x.why] || 0) + 1; return m; }, {})).map(([w, n]) => `<div>${n}: ${esc(w)}</div>`).join('')}</details>` : ''}</div>
          <div class="grid grid-cols-2 gap-3">
            <label class="block"><span class="${LABEL}">Background</span><select data-w="ground" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['dark', 'Dark'], ['red', 'Red']], d.ground)}</select></label>
            <label class="block"><span class="${LABEL}">Design</span><select data-w="layout" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['', 'Arthur chooses'], ...S.o.pipeline.layouts.map(l => [l, designName(l)])], d.layout)}</select></label>
            ${d.kind !== 'reel' ? `<label class="block"><span class="${LABEL}">Shape</span><select data-w="format" ${ed ? '' : 'disabled'} class="${INPUT}">${opts([['post', 'Tall 4:5'], ['square', 'Square']], d.format)}</select></label>` : ''}
            ${goes}${when}
          </div>`}
          <div data-part="buttons" class="flex flex-wrap gap-2 pt-2 border-t border-white/10">
            ${ed ? `<button type="submit" class="${DIM}">SAVE</button>${d.own ? '' : `<button type="button" data-a="another" class="${DIM}" ${making ? 'disabled' : ''}>ANOTHER DESIGN</button>${S.o.pipeline.installed && !d.options ? `<button type="button" data-a="options" class="${DIM}" ${d.stage === 'making' || d.stage === 'failed' ? 'disabled' : ''}>TRY EVERY DESIGN</button>` : ''}${d.kind === 'single' && S.o.pipeline.designer === 'ready' ? `<button type="button" data-a="claude" class="${DIM}" ${making || !S.o.pipeline.designs_left ? 'disabled' : ''}>CLAUDE DESIGN (${S.o.pipeline.designs_left})</button>` : ''}`}<button type="button" data-a="send" class="${RED}" ${d.stage === 'making' || d.stage === 'failed' ? 'disabled' : ''}>SEND FOR APPROVAL</button>` : ''}
            ${d.can_approve ? `<button type="button" data-a="approve" data-id="${esc(d.id)}" class="${OKB}">APPROVE</button><button type="button" data-a="reject" data-id="${esc(d.id)}" class="${DIM}">REJECT</button>` : ''}
            ${!d.can_edit && d.mine && !['posted', 'to post'].includes(d.stage) ? `<button type="button" data-a="back" class="${DIM}">TAKE BACK TO CHANGE</button>` : ''}
            ${ed ? `<button type="button" data-a="bin" class="${DIM} text-crimson-hot">DELETE</button>` : ''}
          </div>
        </form>
        ${d.can_move ? `<div data-part="move">${moveForm(d.request, d.post_at)}</div>` : ''}</div>
        <div data-part="options" class="lg:col-span-2">${optionsPart(d, ed && !making)}</div>
        <div data-part="versions" class="lg:col-span-2">${versionsPart(d, ed && !making)}</div>
        ${can('review') && d.boards.length && S.o.pipeline.installed && !d.own && d.made_with !== 'plain' ? `<div data-part="review" class="lg:col-span-2">${reviewPart(d)}</div>` : ''}
      </div>`;
    if (!hold) { show(html, true); return; }
    const fresh = document.createElement('div'); fresh.innerHTML = html;
    fresh.querySelectorAll('[data-part]').forEach(n => { const old = S.over.querySelector(`[data-part="${n.dataset.part}"]`); if (old && !typing(old)) old.replaceWith(n); });
    icons();
  }
  function facesPart(d) {
    if (!d.mine || !d.can_edit || d.stage === 'making') return '';
    const b = (say, t) => `<button type="button" data-a="own-faces" data-say="${say}" class="${DIM}">${t}</button>`;
    const hidden = d.blurred || d.checks.some(c => c.about === 'faces' && c.level === 'fix'), allowed = d.checks.some(c => c.about === 'faces' && c.level === 'ok');
    return hidden ? `<div class="flex flex-wrap gap-2">${b('not_faces', 'NO REAL FACE HERE')}${can('manage') ? b('allowed', 'WE HOLD PERMISSION') : ''}</div>` : allowed || d.not_faces ? `<div>${b('hide', 'HIDE FACES AGAIN')}</div>` : '';
  }
  function whyLine(d) {
    const w = d.why || {}, m = d.measure || {}, bits = [];
    if (w.asked_for) bits.push(d.layout ? 'You chose this design.' : 'Arthur chose this design because it suits the idea.');
    else if (w.photo_fit !== undefined) bits.push(d.photos.length ? 'Arthur picked it because it suits these photos.' : 'Arthur picked it from the designs that work without photos.');
    if (w.his_reviews > 0.1) bits.push('Your reviews count in its favour.');
    if (w.his_reviews < -0.1) bits.push('Your reviews count against it.');
    if ((w.not_offered || []).length) bits.push(`Skipped because you dropped ${w.not_offered.length === 1 ? 'it' : 'them'}: ${w.not_offered.map(designName).join(', ')}.`);
    if (m.total !== undefined) bits.push(`Craft check ${Math.round(m.total)}/100: ${m.thumb >= .7 ? 'the headline reads at grid size' : 'the headline is hard to read at grid size'}. It can't measure taste.`);
    return bits.length ? `<p class="text-xs text-[#A2A2A6]">${esc(bits.join(' '))}</p>` : '';
  }
  function optionsPart(d, ed) {
    const o = d.options; if (!o || !(o.items.length || o.left)) return '';
    return `<section class="hud-card rounded-xl p-4 space-y-3"><div class="flex flex-wrap justify-between gap-2"><h3 class="${HEAD}">THIS POST IN EVERY DESIGN</h3><span class="font-tech text-xs ${o.left ? 'text-sky-300' : 'text-[#96969B]'}">${o.left ? `Drawing: ${o.left} to go` : `${plural(o.items.length, 'design')}${o.items.length < o.total ? `. ${o.total - o.items.length} could not be used, mostly because they need more photos` : ''}`}</span></div>
      <div class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-3">${o.items.map(x => `<button type="button" data-a="use-design" data-layout="${esc(x.layout)}" ${ed ? '' : 'disabled'} class="text-left space-y-1 rounded-lg p-1.5 border-2 ${x.layout === d.made_with ? 'border-crimson-bright' : 'border-transparent hover:border-white/20'}"><img src="${board(x.board)}" alt="In the ${esc(designName(x.layout))} design" loading="lazy" class="w-full rounded"><span class="block text-xs font-bold text-white">${esc(designName(x.layout))}</span><span class="block font-tech text-[10px] ${x.problems.length ? 'text-amber-300' : 'text-[#96969B]'}">${x.layout === d.made_with ? 'IN USE' : x.problems.length ? `${plural(x.problems.length, 'brand rule')} broken` : 'TAP TO USE'}</span></button>`).join('')}</div></section>`;
  }
  function versionsPart(d, ed) {
    const vs = d.versions; if (vs.length < 2) return '';
    const now = vs[vs.length - 1], old = vs.find(v => v.rev === S.compare && v !== now);
    const side = (v, t) => `<div class="space-y-2"><div class="font-tech text-[11px] text-[#A2A2A6]">${t}</div><img src="${board(v.boards[0])}" alt="${esc(v.headline)}" class="w-full rounded-lg"><div class="text-xs text-white">${esc(v.headline)}</div><div class="font-tech text-[10px] text-[#96969B]">${esc(designName(v.made_with))}${v.measure && v.measure.total !== undefined ? ` · craft ${Math.round(v.measure.total)}` : ''}${v.problems.length ? ` · ${plural(v.problems.length, 'brand rule')} broken` : ''}</div></div>`;
    return `<section class="hud-card rounded-xl p-4 space-y-3"><h3 class="${HEAD}">EARLIER VERSIONS</h3><div class="flex gap-2 overflow-x-auto scrollbar-thin">${vs.slice(0, -1).reverse().map(v => `<button type="button" data-a="compare" data-rev="${v.rev}" aria-pressed="${v.rev === S.compare}" class="shrink-0 rounded border-2 ${v.rev === S.compare ? 'border-crimson-bright' : 'border-transparent'}"><img src="${board(v.boards[0])}" alt="${esc(`${v.headline}, ${designName(v.made_with)}`)}" loading="lazy" class="h-20 rounded"></button>`).join('')}</div>
      ${old ? `<div class="grid grid-cols-2 gap-3 max-w-xl">${side(old, 'Then')}${side(now, 'Now')}</div>${ed ? `<button type="button" data-a="go-back" data-rev="${old.rev}" class="${RED}">GO BACK TO THIS ONE</button><p class="text-xs text-[#96969B]">Its words, photos and design come back. The caption stays as it is, and the one showing now is kept here.</p>` : ''}` : '<p class="text-xs text-[#96969B]">Tap one to see it beside the one showing now.</p>'}</section>`;
  }
  function reviewPart(d) {
    const r = S.review, pick = (k, t) => `<button type="button" data-a="verdict" data-v="${k}" aria-pressed="${r.verdict === k}" class="${BTN} border ${r.verdict === k ? 'bg-crimson/25 border-crimson-bright text-white' : 'bg-white/[0.06] border-white/10 text-white'}">${t}</button>`;
    const last = d.reviews.slice(-3).reverse().map(x => `<li class="text-xs text-[#A2A2A6]">${esc({ approved: 'Love it', 'needs changes': 'Change it', rejected: 'No', comment: 'Note' }[x.verdict])}${x.score === null ? '' : `, ${x.score}/10`}${x.words ? `: “${esc(x.words)}”` : ''}</li>`).join('');
    return `<form data-form="review" class="hud-card rounded-xl p-4 space-y-3"><div><h3 class="${HEAD}">WHAT DO YOU THINK OF THE DESIGN?</h3><p class="text-xs text-[#A2A2A6] mt-1">The pipeline learns from this for the next posts. It doesn't approve or change this one.</p></div>
      <div class="flex flex-wrap gap-2">${pick('approved', 'LOVE IT')}${pick('needs changes', 'CHANGE IT')}${pick('rejected', 'NO')}</div>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3"><label class="block"><span class="${LABEL}">What is it about?</span><select data-r="about" class="${INPUT}">${opts(r.verdict === 'approved' ? ABOUT.slice(0, 2) : ABOUT, r.about || '')}</select></label><label class="block"><span class="${LABEL}">Score out of 10, if you like</span><select data-r="score" class="${INPUT}">${opts([['', 'No score'], ...[10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0].map(n => [n, n])], r.score === undefined ? '' : r.score)}</select></label></div>
      <label class="block"><span class="${LABEL}">In your own words</span><textarea data-r="words" rows="2" maxlength="600" class="${INPUT}">${esc(r.words || '')}</textarea></label>
      ${can('teach') ? `<label class="flex items-start gap-2 text-xs text-white"><input type="checkbox" data-r="always" class="mt-0.5" ${r.always ? 'checked' : ''}>Make this a rule for every post from now on.</label>` : ''}
      <button type="submit" class="${RED}" ${r.verdict ? '' : 'disabled'}>SAVE REVIEW</button>${last ? `<ul class="space-y-1">${last}</ul>` : ''}</form>`;
  }
  function openDraft(id) { S.open = { draft: id }; S.page = 0; S.review = {}; S.compare = 0; drawDraft(true); }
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
  // Typing goes on while the server answers: what was typed meanwhile stays, everything else is drawn again.
  async function send(path, body) {
    const o = S.open, was = o.dirty; o.dirty = false;
    try { return await call(path, body); } catch (e) { o.dirty = o.dirty || was; throw e; }
  }
  const redraw = () => drawDraft(!S.open.dirty, S.open.dirty);
  async function save(extra) {
    const id = S.open.draft, c = Object.assign(changes(), extra || {});
    if (!Object.keys(c).length) return S.drafts.find(x => x.id === id);
    const d = await send('/drafts/' + id, c); put(d); redraw(); again(); return d;
  }
  async function act(verb) {
    const j = await send(`/drafts/${S.open.draft}/${verb}`, {});
    if (j.said) toast(j.said, 'ok');
    if (j.id) { put(j); redraw(); }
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
    'own-out': b => { URL.revokeObjectURL(S.own.files[+b.dataset.i].url); S.own.files.splice(+b.dataset.i, 1); draw(true); },
    'own-move': b => { const l = S.own.files, i = +b.dataset.i, j = i + Number(b.dataset.by); [l[i], l[j]] = [l[j], l[i]]; draw(true); },
    'own-faces': async b => {
      const say = b.dataset.say, id = S.open.draft;
      if (say === 'allowed' && !await ask('Let the faces in this design show?', 'Only if you hold signed permission for every child in it, for social media.', 'WE HOLD PERMISSION')) return;
      if (say === 'not_faces' && !await ask('Is there really no face in it?', 'Say so only if it is lettering or a drawing. Nothing will be hidden, and whoever approves it looks too.', 'NO REAL FACE HERE', true)) return;
      put(await call(`/own/${id}/faces`, { say, confirm: true })); drawDraft(true); again();
    },
    moving: b => { S.moving = S.moving === b.dataset.id ? '' : b.dataset.id; draw(true); }, 'move-now': b => moveTo(b.dataset.id, ''),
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
    options: async () => { await save(); await act('options'); }, 'use-design': async b => { const d = await save({ layout: b.dataset.layout }); if (d && S.over.scrollTo) S.over.scrollTo({ top: 0, behavior: 'smooth' }); },
    compare: b => { S.compare = S.compare === Number(b.dataset.rev) ? 0 : Number(b.dataset.rev); drawDraft(false, true); },
    'go-back': async b => { put(await call(`/drafts/${S.open.draft}/versions/${b.dataset.rev}`, {})); S.compare = 0; S.page = 0; drawDraft(true); toast('Back to that version.', 'ok'); },
    verdict: b => { S.review.verdict = b.dataset.v; if (b.dataset.v === 'approved' && !['', 'design'].includes(S.review.about || '')) S.review.about = ''; drawDraft(false, true); },
    judge: async b => {
      const x = S.designs.layouts.find(l => l.id === b.dataset.id), keep = !!b.dataset.keep;
      if (!keep && !await ask(`Drop ${designName(x.name)}?`, 'Arthur stops picking it for new posts. You can still choose it by hand, or keep it again later.', 'DROP', true)) return;
      await call('/designs', { ids: [x.id], keep }); toast(keep ? 'Kept.' : 'Dropped.', 'ok'); await refresh(true);
    },
    settle: async b => { await call('/designs/settle', { about: b.dataset.about, keep: !!b.dataset.keep }); toast('Settled.', 'ok'); await refresh(true); },
    'draw-all': async b => { put(await call(`/drafts/${b.dataset.id}/options`, {})); draw(true); again(); },
    'photo-out': b => save({ photos: S.drafts.find(d => d.id === S.open.draft).photos.filter(p => p !== b.dataset.id) }),
    another: async () => { await save(); await act('another'); }, claude: async () => { await save(); await act('design'); },
    send: async () => { const d = await save(); if (d && d.stage === 'making') { toast('Saved. It is being drawn again: look at it, then send it.', 'warn'); return; } if (d && d.own && d.blurred && !await ask('Part of it is hidden. Send it like this?', 'Arthur thought it saw a face. If it is only lettering or a drawing, go back and press No real face here.', 'SEND IT LIKE THIS', true)) return; await act('submit'); refresh(); },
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
    own: async () => {
      const f = S.own, d = await call('/own', { files: f.files.map(x => x.id), title: f.title, caption: f.caption, channel: f.channel, post_at: f.post_at ? f.post_at + ':00+05:30' : '' });
      f.files.forEach(x => URL.revokeObjectURL(x.url)); Object.assign(f, { files: [], title: '', caption: '', post_at: '' });
      put(d); draw(true); openDraft(d.id); again();
    },
    move: async form => { const v = new FormData(form).get('at'); if (!v) { toast('Pick a time first.', 'warn'); return; } document.activeElement.blur(); await moveTo(form.dataset.id, v + ':00+05:30'); },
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
    review: async () => {
      const r = S.review, d = S.drafts.find(x => x.id === S.open.draft);
      const j = await call(`/drafts/${d.id}/review`, { verdict: r.verdict, words: r.words || '', about: r.about || '', always: !!r.always, score: r.score === undefined || r.score === '' ? null : Number(r.score) });
      put(j); S.review = {}; drawDraft(false, true); toast(j.learned.length ? 'Saved. The next designs take it into account.' : 'Saved.', 'ok');
    },
    numbers: async form => {
      const want = [...new Set((new FormData(form).get('numbers').match(/\d+/g) || []).map(Number))], have = S.designs.directions.map(x => Number(x.number)), bad = want.filter(n => !have.includes(n));
      if (!want.length || bad.length) { toast(bad.length ? `There is no board ${bad.join(', ')}.` : 'Type the numbers first.', 'warn'); return; }
      await call('/designs', { ids: want.map(n => 'direction:' + String(n).padStart(2, '0')), keep: true }); document.activeElement.blur(); toast(`${plural(want.length, 'board')} kept.`, 'ok'); await refresh(true);
    },
    faces: async form => { const g = new FormData(form); if (!g.get('sure')) { toast('Tick the box to confirm you hold the forms.', 'warn'); return; } await call('/faces', { event: S.open.event, allow: true, scopes: g.getAll('scope'), confirm: true }); toast('Recorded.', 'ok'); close(); refresh(true); },
    name: async form => { const g = S.people.groups[+form.dataset.i], name = new FormData(form).get('name'); if (!String(name).trim()) return; await call('/people/name', { faces: g.faces, name }); document.activeElement.blur(); refresh(true); }
  };
  function onSubmit(e) { e.preventDefault(); const f = e.target, k = f.dataset.form; if (!FORMS[k] || f.dataset.busy) return; f.dataset.busy = '1'; FORMS[k](f).catch(oops).finally(() => { delete f.dataset.busy; }); }
  function onChange(e) {
    const t = e.target;
    if (t.hasAttribute('data-own')) { const l = [...t.files]; t.value = ''; addOwn(l).catch(oops); return; }
    if (t.hasAttribute('data-own-new')) { const l = [...t.files]; t.value = ''; toast('Adding the new version.', 'ok'); ownUpload(l).then(got => { got.forEach(x => URL.revokeObjectURL(x.url)); return got.length === l.length ? save({ files: got.map(x => x.id) }) : null; }).catch(oops); return; }
    if (t.dataset.o) { S.own[t.dataset.o] = t.value; if (t.dataset.o === 'channel') { t.blur(); draw(true); } return; }
    if (t.hasAttribute('data-files')) { startUpload([...t.files]); t.value = ''; return; }
    if (t.dataset.r) { S.review[t.dataset.r] = t.type === 'checkbox' ? t.checked : t.value; return; }
    if (t.dataset.f) { S.form[t.dataset.f] = t.value; return; }
    if (t.dataset.d) { S.drop[t.dataset.d] = t.value; if (t.dataset.d === 'event') { t.blur(); draw(true); } return; }
    if (t.dataset.q) { t.blur(); setFilter({ [t.dataset.q]: t.dataset.q === 'min_score' ? Number(t.value) : t.value }); }
  }
  function onInput(e) {
    const t = e.target;
    if (t.dataset.f) S.form[t.dataset.f] = t.value;
    if (t.dataset.d) S.drop[t.dataset.d] = t.value;
    if (t.dataset.o) S.own[t.dataset.o] = t.value;
  }

  // ---------- into the page ----------
  function mount(root, opt) {
    S.opt = Object.assign({ login: '/login?next=/api/v1/ui' }, opt);
    if (!S.el) {
      S.el = document.createElement('div'); S.el.className = 'space-y-4'; S.el.id = 'social-studio';
      S.head = document.createElement('div'); S.body = document.createElement('div'); S.el.append(S.head, S.body);
      S.el.addEventListener('click', onClick); S.el.addEventListener('submit', onSubmit); S.el.addEventListener('change', onChange); S.el.addEventListener('input', onInput);
      S.el.addEventListener('dragover', e => { if (S.tab === 'upload') e.preventDefault(); });
      S.el.addEventListener('drop', e => { if (S.tab !== 'upload') return; e.preventDefault(); addOwn([...e.dataTransfer.files]).catch(oops); });
      S.el.addEventListener('dragover', e => { if (S.tab === 'photos' && !S.picking) { e.preventDefault(); const z = S.el.querySelector('[data-dropzone]'); if (z) z.style.outline = '2px solid #FF1F2D'; } });
      S.el.addEventListener('dragleave', () => { const z = S.el.querySelector('[data-dropzone]'); if (z) z.style.outline = ''; });
      S.el.addEventListener('drop', async e => { if (S.tab !== 'photos' || S.picking) return; e.preventDefault(); const z = S.el.querySelector('[data-dropzone]'); if (z) z.style.outline = ''; try { startUpload(await filesFrom(e.dataTransfer)); } catch (x) { oops(x); } });
      document.addEventListener('input', e => { if (S.over && S.over.contains(e.target) && e.target.dataset.r) { if (e.target.type !== 'checkbox') S.review[e.target.dataset.r] = e.target.value; return; } if (S.over && S.over.contains(e.target)) { if (S.open) S.open.dirty = true; const c = S.over.querySelector('[data-count]'); if (c && e.target.dataset.w === 'caption') c.textContent = e.target.value.length; } });
      document.addEventListener('keydown', e => { if (e.key === 'Escape' && S.open && !typing(S.over)) close(); });
      window.addEventListener('beforeunload', e => { if (S.up.running) e.preventDefault(); });
    }
    if (S.el.parentNode !== root) { root.innerHTML = ''; root.appendChild(S.el); drawHead(); if (!S.drawn) drawBody(true); }
    refresh();
  }
  window.SocialStudio = { mount, isOpen: () => !!S.open };
})();
