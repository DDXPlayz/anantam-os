'use strict';
const $ = id => document.getElementById(id);
const KEYS = [...document.querySelectorAll('#keys input')].map(i => i.id);
let typedAccount = false;

async function call(what, data, working) {
  const buttons = [...document.querySelectorAll('button')];
  if (working) { buttons.forEach(b => { b.disabled = true; }); say(working); }
  const r = await window.arthurSetup.call(what, data) || { error: 'That did not work. Close this window and open it again.' };
  if (working) buttons.forEach(b => { b.disabled = false; });
  if (r.error) say(r.error, true); else if (r.said !== undefined) say(r.said);
  return r;
}
function say(text, bad) { $('said').textContent = text; $('said').className = bad ? 'bad' : ''; if (text) $('said').scrollIntoView({ block: 'nearest' }); }
function typed() { return Object.fromEntries(KEYS.map(k => [k, $(k).value])); }
function who() { return { name: $('name').value, account: $('account').value }; }

async function show() {
  const s = await window.arthurSetup.call('state');
  document.querySelectorAll('.first').forEach(e => { e.hidden = !s.first; });
  document.querySelectorAll('.later').forEach(e => { e.hidden = s.first; });
  $('title').textContent = s.first ? 'Set up Arthur' : 'Settings and keys';
  $('lead').textContent = s.first ? 'Two short steps, then you choose a password. Everything is kept on this computer.' : 'Arthur runs on this computer.';
  $('who-title').textContent = s.first ? 'You' : 'Your sign-in';
  $('claude').textContent = s.claude ? 'Claude Code is installed on this computer. If you are signed in to it, Arthur uses your Claude plan for writing. Conversation uses the free keys above.'
    : 'For writing with your Claude plan, install Claude Code on this computer and sign in to it. Arthur finds it by himself. Conversation uses the free keys above.';
  if (!$('name').value) $('name').value = s.name;
  if (!$('account').value) $('account').value = s.account;
  $('stay').hidden = !s.moved;
  for (const k of KEYS) {
    const f = s.fields[k];
    $(k).value = f.value && !s.first ? f.value : '';
    if (f.set && f.value === undefined) $(k).placeholder = 'Saved';
    else if (k !== 'TEAM_IDS') $(k).placeholder = k === 'HOME_CITY' ? 'New Delhi' : '';
  }
  if (s.first) $('name').focus();
}

$('name').addEventListener('input', async () => { if (!typedAccount && !$('begin').hidden) $('account').value = $('name').value.trim() ? await window.arthurSetup.call('accountFor', $('name').value) : ''; });
$('account').addEventListener('input', () => { typedAccount = true; });
$('begin').addEventListener('click', async () => { const r = await call('begin', { ...who(), keys: typed() }, 'Starting Arthur. The first start takes up to a minute…'); if (r.error) { const e = r.error; await show(); say(e, true); } });
$('save').addEventListener('click', async () => { const r = await call('save', { keys: typed() }, 'Saving and restarting…'); if (!r.error) await show(); });
$('signin').addEventListener('click', () => call('signIn', who(), 'One moment…'));
$('file').addEventListener('click', () => call('file'));
$('restart').addEventListener('click', () => call('restart', {}, 'Restarting…'));
$('check').addEventListener('click', () => call('check', {}, 'Asking each service once. This takes up to a minute…'));
$('addDesigns').addEventListener('click', () => call('addDesigns', {}, 'Adding the design pack…'));
$('connect').addEventListener('click', () => call('connect'));
for (const [id, text] of [['bringIn', 'Bringing the data in. Large photo libraries take a while…'], ['packUp', 'Packing…'], ['stay', 'One moment…']]) {
  $(id).addEventListener('click', async () => { const r = await call(id, {}, text); if (!r.error) await show(); });
}
show();
