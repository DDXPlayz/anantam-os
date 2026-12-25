/* A.R.T.H.U.R. Mobile: account, sign-in and team screens (ADR-0011, on the shared sign-in API of ADR-0012).
 *
 * Kept apart from the phone page (arthur-mobile.html) so the accounts work can change without touching it.
 * Everything goes through window.AOSAuth (/login/auth-kit.js) and /api/v1/auth/*: passkeys, opt-in face sign-in,
 * trusted devices, sessions, signing out and switching person, and for managers the team's accounts and invites.
 * Screens use the phone design's bottom sheet (#detail-sheet-root) and toast (#mob-toast).
 *
 *   ArthurMobileAccount.openAccount()       the "Gaze / login" sheet
 *   ArthurMobileAccount.renderTeam(root)    the Team & RBAC view
 *   ArthurMobileAccount.switchPerson()      sign out here and sign in as someone else
 */
(function () {
  'use strict';
  const NEXT = '/api/v1/mobile/';
  const BTN = 'py-2.5 rounded-xl font-hud text-[10px] tracking-widest';
  const RED = `${BTN} bg-crimson text-white disabled:opacity-40`;
  const DIM = `${BTN} bg-white/[0.06] border border-white/10 text-white disabled:opacity-40`;
  const ROW = 'p-3 rounded-xl bg-white/[0.03] border border-white/10';
  const A = { me: null, accounts: null, notch: null };

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const words = s => String(s || '').replace(/_/g, ' ');
  // Accounts whose access is set from chat (wiring_accounts) have role 'chat' and no dashboard permissions list.
  const roleWords = r => r === 'chat' ? 'ACCESS FROM CHAT' : words(r || 'member').toUpperCase();
  function when(ts) { return ts ? new Date(ts * 1000).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }) : 'never'; }
  let toastTimer = null;
  function toast(msg) {
    const el = $('mob-toast'); el.textContent = msg; el.classList.remove('hidden');
    clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.add('hidden'), 3200);
  }
  function icons() { if (window.lucide) window.lucide.createIcons(); }
  function sheet(title, inner) {
    $('detail-sheet-panel').innerHTML = `
      <div class="w-10 h-1 rounded-full bg-white/20 mx-auto"></div>
      <div class="flex justify-between items-start">
        <div><div class="font-tech text-[10px] text-crimson-hot">ANANTAM OS · ACCOUNT</div><h3 class="font-hud text-sm font-bold text-white mt-0.5">${title}</h3></div>
        <button id="acct-close" type="button" class="p-1.5 rounded-full bg-white/10 text-[#9AA0B4]"><i data-lucide="x" class="w-4 h-4"></i></button>
      </div>${inner}`;
    $('detail-sheet-root').classList.remove('hidden');
    $('acct-close').onclick = closeSheet;
    icons();
  }
  function closeSheet() {
    $('detail-sheet-root').classList.add('hidden');
    if (A.notch) A.notch.close();
    const cam = $('acct-video'); if (cam && cam.srcObject) cam.srcObject.getTracks().forEach(t => t.stop());
  }
  const toLogin = (extra) => { location.href = `/login?${extra ? extra + '&' : ''}next=${encodeURIComponent(NEXT)}`; };

  async function loadMe() {
    try { A.me = await AOSAuth.api('GET', '/api/v1/auth/me'); return A.me; }
    catch (e) { if (e.status === 401) toLogin(); throw e; }
  }

  /** Security changes ask for a passkey or password from the last 15 minutes (HTTP 428): ask once, then retry. */
  function confirmIdentity() {
    return new Promise((resolve, reject) => {
      const me = A.me || {};
      const hasPk = (me.passkeys || []).length && AOSAuth.supportsPasskeys();
      const hasPw = me.account && me.account.has_password;
      const back = $('detail-sheet-panel').innerHTML;
      sheet('CONFIRM IT\'S YOU', `
        <p class="text-xs text-[#A8B0C2]">This needs your passkey or password from the last 15 minutes.</p>
        ${hasPk ? `<button id="cf-pk" type="button" class="w-full ${RED}">USE MY PASSKEY</button>` : ''}
        ${hasPw ? `<form id="cf-pw" class="flex gap-2"><input id="cf-pw-in" type="password" autocomplete="current-password" placeholder="Password" class="flex-1 min-w-0 h-11 bg-black/70 border border-white/15 rounded-xl px-3 text-sm text-white outline-none" required><button class="shrink-0 px-4 ${DIM}">CONFIRM</button></form>` : ''}
        ${!hasPk && !hasPw ? '<p class="text-xs text-amber-300">This account has no passkey or password yet. Open the setup link a manager sent you, or use a recovery code on the sign-in page.</p>' : ''}
        <button id="cf-cancel" type="button" class="w-full ${DIM}">CANCEL</button>`);
      const done = ok => { $('detail-sheet-panel').innerHTML = back; ok ? resolve() : reject(new Error('Cancelled.')); };
      $('cf-cancel').onclick = () => { done(false); closeSheet(); };
      const pk = $('cf-pk');
      if (pk) pk.onclick = () => AOSAuth.passkeyConfirm().then(() => done(true)).catch(e => toast(e.name === 'NotAllowedError' ? 'Passkey cancelled.' : e.message));
      const pw = $('cf-pw');
      if (pw) pw.onsubmit = ev => { ev.preventDefault(); AOSAuth.api('POST', '/api/v1/auth/confirm/password', { password: $('cf-pw-in').value }).then(() => done(true)).catch(e => toast(e.message)); };
    });
  }
  async function withStrong(fn) {
    try { return await fn(); } catch (e) { if (e.status !== 428) throw e; await confirmIdentity(); return fn(); }
  }
  /** For the rest of the app: approving after a face sign-in (ADR-0023). Leaves the sheet as it found it. */
  async function confirm() {
    const wasClosed = $('detail-sheet-root').classList.contains('hidden');
    if (!A.me) await loadMe();
    try { await confirmIdentity(); } finally { if (wasClosed) closeSheet(); }
  }
  const fail = e => { if (e && e.message !== 'Cancelled.') toast(e.name === 'NotAllowedError' ? 'Cancelled on the device.' : e.message); };

  // -- the "Gaze / login" sheet -------------------------------------------------------------------------------
  async function openAccount() {
    sheet('GAZE / LOGIN', '<div class="font-tech text-xs text-[#8E95A8] py-6 text-center">Loading your account…</div>');
    try { await loadMe(); } catch (e) { fail(e); return; }
    drawAccount();
  }

  function drawAccount() {
    const me = A.me, acc = me.account, pkOk = AOSAuth.supportsPasskeys();
    const weak = me.session.strong ? '' : `<p class="font-tech text-[10px] text-amber-300">Signed in with ${me.session.method === 'face' ? 'your face' : 'the chat link'}: changes here ask for your passkey or password.</p>`;
    sheet('GAZE / LOGIN', `
      <div class="${ROW} flex items-center justify-between gap-3">
        <div class="min-w-0"><div class="text-sm font-bold text-white truncate">${esc(acc.name || acc.id)}</div>
          <div class="font-tech text-[10px] text-crimson-hot">${esc(roleWords(acc.role))} · ${me.permissions.length} grants · ${esc(me.session.method)}</div></div>
        <div id="acct-mark" class="w-12 h-12 shrink-0"></div>
      </div>

      <div class="space-y-2">
        <div class="font-tech text-[10px] text-[#8E95A8]">FACE SIGN-IN · ${me.face ? '<span class="text-emerald-400">ON</span>' : 'OFF'}</div>
        <div class="font-tech text-[10px] text-[#8E95A8]">${me.face ? `Set up ${when(me.face.created_at)} · last used ${when(me.face.last_used)}` : (me.face_available ? 'Opt-in. Works only on devices you trust.' : esc(me.face_note))}</div>
        <div id="acct-cam" class="hidden w-28 h-28 mx-auto rounded-full overflow-hidden border-2 border-crimson-bright/60"><video id="acct-video" class="w-full h-full object-cover" style="transform:scaleX(-1)" autoplay muted playsinline></video></div>
        ${me.face_available ? `
          <p class="text-xs text-[#A8B0C2] p-3 rounded-xl bg-crimson/[0.08] border border-crimson/25 leading-snug">${esc(me.consent_text)}</p>
          <label class="flex items-center gap-2 text-sm text-[#C8CEE0]"><input type="checkbox" id="acct-consent"> I agree</label>
          <div class="grid grid-cols-2 gap-2">
            <button id="acct-face" type="button" disabled class="${RED}">${me.face ? 'SCAN AGAIN' : 'SCAN MY FACE'}</button>
            <button id="acct-face-del" type="button" ${me.face ? '' : 'disabled'} class="${DIM}">DELETE TEMPLATE</button>
          </div>` : `<button id="acct-face-del" type="button" ${me.face ? '' : 'disabled'} class="w-full ${DIM}">DELETE TEMPLATE</button>`}
      </div>

      <div class="space-y-2">
        <div class="font-tech text-[10px] text-[#8E95A8]">PASSKEYS</div>
        ${me.passkeys.map(k => `<div class="${ROW} flex items-center justify-between gap-2"><div class="min-w-0"><div class="text-xs font-bold text-white">${esc(k.nickname)}</div><div class="font-tech text-[10px] text-[#8E95A8]">added ${when(k.created_at)} · used ${when(k.last_used)}</div></div><button type="button" data-pk-del="${esc(k.id)}" class="shrink-0 px-3 py-1 rounded-lg bg-white/[0.06] border border-white/10 font-tech text-[10px] text-white">REMOVE</button></div>`).join('') || '<div class="text-xs text-[#A8B0C2]">No passkeys yet. Your phone uses Face ID or the fingerprint sensor.</div>'}
        <button id="acct-pk-add" type="button" ${pkOk ? '' : 'disabled'} class="w-full ${RED}">${pkOk ? 'ADD A PASSKEY ON THIS PHONE' : 'THIS BROWSER HAS NO PASSKEYS'}</button>
        <button id="acct-trust" type="button" ${me.this_device_trusted ? 'disabled' : ''} class="w-full ${DIM}">${me.this_device_trusted ? 'THIS PHONE IS TRUSTED' : 'TRUST THIS PHONE'}</button>
      </div>

      <div class="space-y-2">
        <div class="font-tech text-[10px] text-[#8E95A8]">SIGNED IN ON</div>
        ${me.sessions.map(s => `<div class="${ROW} flex items-center justify-between gap-2"><div class="min-w-0"><div class="text-xs text-white truncate">${esc(s.agent || 'A device')}${s.current ? ' · this one' : ''}</div><div class="font-tech text-[10px] text-[#8E95A8]">${esc(s.method || '')} · ${when(s.last_seen || s.created_at)}</div></div>${s.current ? '' : `<button type="button" data-sess="${esc(s.id)}" class="shrink-0 px-3 py-1 rounded-lg bg-white/[0.06] border border-white/10 font-tech text-[10px] text-white">END</button>`}</div>`).join('')}
        <div class="grid grid-cols-2 gap-2">
          <button id="acct-switch" type="button" class="${DIM}">SWITCH PERSON</button>
          <button id="acct-out" type="button" class="${BTN} bg-crimson/20 border border-crimson-bright/60 text-crimson-hot">SIGN OUT</button>
        </div>
      </div>
      ${weak}`);
    if (AOSAuth.FaceMark) new AOSAuth.FaceMark($('acct-mark')).set(me.face ? 'resting' : 'scanning');

    const consent = $('acct-consent'), scan = $('acct-face');
    if (consent) consent.onchange = () => { scan.disabled = !consent.checked; };
    if (scan) scan.onclick = async () => {
      scan.disabled = true; $('acct-cam').classList.remove('hidden');
      A.notch = A.notch || new AOSAuth.Notch();
      try {
        await withStrong(() => AOSAuth.faceCeremony('enroll', A.notch, $('acct-video'), { consent: true }));
        toast('Face sign-in is set up and this phone is trusted.');
      } catch (e) { fail(e); }
      setTimeout(() => A.notch && A.notch.close(), 2000);
      reopen();
    };
    $('acct-face-del').onclick = () => AOSAuth.api('DELETE', '/api/v1/auth/face').then(() => { toast('Your face template was deleted from the server.'); reopen(); }).catch(fail);
    $('acct-pk-add').onclick = () => withStrong(() => AOSAuth.passkeyAdd()).then(k => { toast(`Passkey added (${k.nickname}).`); reopen(); }).catch(fail);
    $('acct-trust').onclick = () => withStrong(() => AOSAuth.api('POST', '/api/v1/auth/devices/trust', { label: AOSAuth.deviceName() })).then(() => { toast('This phone is trusted for face sign-in.'); reopen(); }).catch(fail);
    document.querySelectorAll('[data-pk-del]').forEach(b => { b.onclick = () => withStrong(() => AOSAuth.api('DELETE', `/api/v1/auth/passkeys/${encodeURIComponent(b.dataset.pkDel)}`)).then(() => { toast('Passkey removed. Also delete it from the phone\'s password manager.'); reopen(); }).catch(fail); });
    document.querySelectorAll('[data-sess]').forEach(b => { b.onclick = () => AOSAuth.api('DELETE', `/api/v1/auth/sessions/${encodeURIComponent(b.dataset.sess)}`).then(reopen).catch(fail); });
    $('acct-switch').onclick = switchPerson;
    $('acct-out').onclick = () => AOSAuth.api('POST', '/api/v1/auth/logout', {}).then(() => toLogin()).catch(fail);
  }
  function reopen() { loadMe().then(drawAccount).catch(fail); }

  function switchPerson() {
    AOSAuth.api('POST', '/api/v1/auth/logout', {}).catch(() => {}).then(() => toLogin('switch=1'));
  }

  // -- Team & RBAC --------------------------------------------------------------------------------------------
  async function renderTeam(root, me) {
    let data;
    try { data = await AOSAuth.api('GET', '/api/v1/auth/accounts'); }
    catch (e) { if (e.status !== 403) toast(e.message); data = null; }
    A.accounts = data;
    const list = data ? data.accounts.filter(a => a.status !== 'deleted') : [{ id: me, name: me, role: '', permissions: [], status: 'active' }];
    root.innerHTML = `
      <div class="space-y-3">
        <div class="flex items-center justify-between">
          <span class="font-hud text-xs tracking-[0.2em] text-crimson-hot">TEAM & RBAC</span>
          ${data && data.can_manage ? '<button type="button" id="team-invite" class="px-3 py-1.5 rounded-lg bg-crimson/20 border border-crimson-bright/60 font-hud text-[9px] tracking-widest text-white">INVITE</button>' : ''}
        </div>
        ${list.map(m => `
          <div class="hud-card rounded-2xl p-4 flex items-center justify-between">
            <div class="min-w-0"><div class="text-sm font-bold text-white truncate">${esc(m.name || m.id)}</div><div class="font-tech text-[10px] text-crimson-hot">${esc(roleWords(m.role))}${m.permissions ? ` · ${m.permissions.length} grants` : ''}${m.status && m.status !== 'active' ? ' · ' + esc(m.status.toUpperCase()) : ''}${m.locked ? ' · LOCKED' : ''}</div></div>
            ${m.id === me ? '<span class="px-3 py-1.5 font-tech text-[10px] text-emerald-400">YOU</span>' : `<div class="flex gap-1.5 shrink-0">${data && data.can_manage ? `<button type="button" data-manage="${esc(m.id)}" class="px-3 py-1.5 rounded-lg bg-white/[0.06] border border-white/10 font-tech text-[10px] text-white">MANAGE</button>` : ''}<button type="button" data-swop="${esc(m.id)}" class="px-3 py-1.5 rounded-lg bg-white/[0.06] border border-white/10 font-tech text-[10px] text-white">SWITCH</button></div>`}
          </div>`).join('')}
        ${data ? '' : '<div class="font-tech text-[11px] text-[#8E95A8]">Only people who can view the team see everyone here.</div>'}
      </div>`;
    // Switching person signs out here; the other person signs in with their own passkey, password or face.
    root.querySelectorAll('[data-swop]').forEach(b => { b.onclick = () => { toast(`Signing out so ${b.dataset.swop} can sign in with their own passkey, password or face.`); setTimeout(switchPerson, 900); }; });
    root.querySelectorAll('[data-manage]').forEach(b => { b.onclick = () => manage(b.dataset.manage, root, me); });
    const inv = $('team-invite'); if (inv) inv.onclick = () => invite(root, me);
  }

  function roleOptions(current) {
    const roles = Object.keys((A.accounts || {}).roles || {});
    return roles.concat(A.accounts && A.accounts.chat_role ? [A.accounts.chat_role] : [])
      .map(r => `<option value="${esc(r)}" ${r === current ? 'selected' : ''}>${esc(words(r))}</option>`).join('');
  }

  function invite(root, me) {
    sheet('INVITE SOMEONE', `
      <form id="inv-form" class="space-y-2.5">
        <input id="inv-name" type="text" placeholder="Their name" required class="w-full h-11 bg-black/70 border border-white/15 rounded-xl px-3 text-sm text-white outline-none" />
        <input id="inv-acct" type="text" placeholder="Account (e.g. their first name)" required class="w-full h-11 bg-black/70 border border-white/15 rounded-xl px-3 text-sm text-white outline-none" />
        <input id="inv-mail" type="email" placeholder="Email (optional)" class="w-full h-11 bg-black/70 border border-white/15 rounded-xl px-3 text-sm text-white outline-none" />
        <select id="inv-role" class="w-full rounded-xl bg-black/80 border border-white/15 px-3 py-2.5 text-xs font-tech text-white">${roleOptions('')}</select>
        <button type="submit" class="w-full ${RED}">CREATE INVITE LINK</button>
      </form><div id="inv-out"></div>`);
    $('inv-form').onsubmit = ev => {
      ev.preventDefault();
      const body = { account: $('inv-acct').value.trim(), name: $('inv-name').value.trim(), role: $('inv-role').value, email: $('inv-mail').value.trim() || null };
      withStrong(() => AOSAuth.api('POST', '/api/v1/auth/accounts', body)).then(r => {
        $('inv-out').innerHTML = `<div class="${ROW} space-y-2"><div class="font-tech text-[10px] text-[#8E95A8]">SEND THIS LINK YOURSELF · VALID ${r.expires_days} DAYS</div><div class="text-xs text-white break-all select-all">${esc(r.invite_link)}</div><button type="button" id="inv-copy" class="w-full ${DIM}">COPY</button></div>`;
        $('inv-copy').onclick = () => navigator.clipboard.writeText(r.invite_link).then(() => toast('Copied.')).catch(() => toast('Long-press the link to copy it.'));
        renderTeam(root, me);
      }).catch(fail);
    };
  }

  function manage(id, root, me) {
    const a = ((A.accounts || {}).accounts || []).find(x => x.id === id); if (!a) return;
    sheet(esc(a.name || a.id).toUpperCase(), `
      <div class="font-tech text-[10px] text-[#8E95A8]">${a.passkeys} passkeys · face ${a.face ? 'on' : 'off'} · ${a.has_password ? 'password set' : 'no password'}</div>
      <select id="mg-role" class="w-full rounded-xl bg-black/80 border border-white/15 px-3 py-2.5 text-xs font-tech text-white">${roleOptions(a.role)}</select>
      <div class="grid grid-cols-2 gap-2">
        <button id="mg-active" type="button" class="${DIM}">${a.status === 'disabled' ? 'ENABLE' : 'DISABLE'}</button>
        <button id="mg-reset" type="button" class="${DIM}">RESET LINK</button>
        ${a.locked ? `<button id="mg-unlock" type="button" class="${DIM}">UNLOCK</button>` : ''}
      </div><div id="mg-out"></div>`);
    const act = (fn, msg) => withStrong(fn).then(r => { if (msg) toast(msg); renderTeam(root, me); return r; }).catch(fail);
    $('mg-role').onchange = e => act(() => AOSAuth.api('PATCH', `/api/v1/auth/accounts/${encodeURIComponent(id)}`, { role: e.target.value }), 'Role changed.');
    $('mg-active').onclick = () => act(() => AOSAuth.api('PATCH', `/api/v1/auth/accounts/${encodeURIComponent(id)}`, { active: a.status === 'disabled' }), a.status === 'disabled' ? 'Account enabled.' : 'Account disabled and signed out everywhere.').then(closeSheet);
    $('mg-reset').onclick = () => act(() => AOSAuth.api('POST', `/api/v1/auth/accounts/${encodeURIComponent(id)}/reset-link`, {})).then(r => {
      if (r && r.reset_link) $('mg-out').innerHTML = `<div class="${ROW} space-y-1"><div class="font-tech text-[10px] text-[#8E95A8]">SEND THIS LINK YOURSELF · VALID ${r.expires_hours} HOURS</div><div class="text-xs text-white break-all select-all">${esc(r.reset_link)}</div></div>`;
    });
    const un = $('mg-unlock'); if (un) un.onclick = () => act(() => AOSAuth.api('POST', `/api/v1/auth/accounts/${encodeURIComponent(id)}/unlock`, {}), 'Unlocked.');
  }

  window.ArthurMobileAccount = { openAccount, renderTeam, switchPerson, closeSheet, confirm };
})();
