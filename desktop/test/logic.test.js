'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('path');
const L = require('../lib/logic');

test('config merges defaults and finds the venv python', () => {
  const c = L.mergeConfig({ aosUrl: 'http://127.0.0.1:8000/', wake: { act_at: 0.9 } }, '/x/repo/desktop', {});
  assert.strictEqual(c.aosUrl, 'http://127.0.0.1:8000');
  assert.strictEqual(c.wake.act_at, 0.9);
  assert.strictEqual(c.wake.confirm_at, 0.55);
  assert.strictEqual(c.repoDir, path.resolve('/x/repo'));
  assert.ok(c.python.includes('.venv'));
  assert.ok(L.pythonIn('D:/r', 'win32').endsWith('python.exe'), 'no console window on Windows');
  assert.throws(() => L.mergeConfig({ aosUrl: 'file:///c' }, '.'));
});

test('SSE parser handles split chunks and keepalives', () => {
  const got = [];
  const p = new L.SSEParser(e => got.push(e));
  p.push(Buffer.from('data: {"type":"wa'));
  p.push(Buffer.from('ke","confidence":0.9}\n\n: keepalive\n\ndata: not json\n\n'));
  p.push(Buffer.from('data: {"type":"mic","on":false}\r\n\r\n'));
  assert.deepStrictEqual(got.map(e => e.type), ['wake', 'mic']);
});

test('notch sits at the top centre', () => {
  const b = L.notchBounds({ x: 1920, y: 0, width: 1920, height: 1040 }, 440, 230);
  assert.deepStrictEqual(b, { x: 2660, y: 0, width: 440, height: 230 });
});

test('tray says plainly when the mic is off', () => {
  assert.match(L.trayState({ mic: false }).tip, /OFF/);
  assert.strictEqual(L.trayState({ mic: false }).icon, 'off');
  assert.strictEqual(L.trayState({ mic: true, engine: 'none' }).icon, 'warn');
  assert.match(L.trayState({ mic: true, engine: 'vosk', state: 'idle' }).tip, /listening/);
});

test('backoff grows and caps', () => {
  assert.strictEqual(L.backoff(0), 1000);
  assert.strictEqual(L.backoff(10), 30000);
});

test('bridge answers only the app origin', () => {
  assert.ok(L.sameOrigin('http://127.0.0.1:8000/api/v1/desktop/notch', 'http://127.0.0.1:8000'));
  assert.ok(!L.sameOrigin('https://evil.example/x', 'http://127.0.0.1:8000'));
  assert.ok(!L.sameOrigin('garbage', 'http://127.0.0.1:8000'));
});

test('a local server starts only in local mode', () => {
  assert.ok(L.shouldStartServer(L.mergeConfig({}, '.', {})), 'default: this PC runs Arthur');
  assert.ok(!L.shouldStartServer(L.mergeConfig({ startServer: false }, '.', {})));
  const remote = L.mergeConfig({ aosUrl: 'https://os.example.org' }, '.', {});
  assert.ok(!L.shouldStartServer(remote), 'Arthur on the server: no second copy here');
  const byEnv = L.mergeConfig({ aosUrl: 'http://127.0.0.1:8000' }, '.', { ARTHUR_SERVER_URL: 'https://os.example.org/' });
  assert.strictEqual(byEnv.aosUrl, 'https://os.example.org');
  assert.ok(!L.shouldStartServer(byEnv), 'ARTHUR_SERVER_URL elsewhere wins over the settings file');
  assert.ok(L.isLocalUrl('http://localhost:8000'));
  assert.ok(!L.isLocalUrl('http://127.0.0.1.evil.example'));
  assert.throws(() => L.mergeConfig({}, '.', { ARTHUR_SERVER_URL: 'ftp://x' }));
});

test('the address of another Arthur: https, or this computer', () => {
  assert.strictEqual(L.homeAddress(' my-pc.tail1234.ts.net/api/v1/ui '), 'https://my-pc.tail1234.ts.net');
  assert.strictEqual(L.homeAddress('https://os.example.org/mobile?x=1'), 'https://os.example.org');
  assert.strictEqual(L.homeAddress('localhost:8000'), 'http://localhost:8000');
  for (const bad of ['', 'http://192.168.1.4:8000', 'ftp://x', 'https://me:pw@os.example.org', 'file:///etc/passwd', 'http://127.0.0.1.evil.example']) {
    assert.throws(() => L.homeAddress(bad), Error, bad);
  }
});

test('Mac: hotkeys, PATH, the app folder and start at sign-in', () => {
  assert.strictEqual(L.hotkeyLabel('Control+Alt+A', 'darwin'), 'Control+Option+A');
  assert.strictEqual(L.hotkeyLabel('Control+Alt+A', 'win32'), 'Ctrl+Alt+A');
  const p = L.childPath('darwin', '/usr/bin:/bin', '/Users/x').split(':');
  assert.deepStrictEqual(p.slice(0, 3), ['/usr/bin', '/bin', '/opt/homebrew/bin']);
  assert.strictEqual(L.childPath('win32', 'C:\\x;D:\\y', 'C:\\u'), 'C:\\x;D:\\y');
  assert.strictEqual(L.appBundle('/Users/x/Applications/Arthur.app/Contents/MacOS/Electron'), '/Users/x/Applications/Arthur.app');
  assert.strictEqual(L.appBundle('/repo/node_modules/electron/dist/electron'), '');
  assert.match(L.launchAgent('/Users/a&b/Arthur.app'), /<string>\/Users\/a&amp;b\/Arthur\.app<\/string>/);
});

test('the app from the DMG uses what it carries and keeps its data outside', () => {
  const bundle = { root: '/Applications/Arthur.app/Contents/Resources', home: '/Users/x/Library/Application Support/Arthur/home' };
  const c = L.mergeConfig({ python: '/old/.venv/bin/python', repoDir: '/old' }, '/ignored', {}, bundle);
  assert.strictEqual(c.python, bundle.root + '/python/bin/python3');
  assert.strictEqual(c.repoDir, bundle.root + '/arthur');
  assert.strictEqual(c.workDir, bundle.home);
  const env = L.bundleEnv(bundle, bundle.home + '/arthur-desktop.json');
  assert.strictEqual(env.PYTHONDONTWRITEBYTECODE, '1');
  assert.strictEqual(env.AOS_ENV_FILE, bundle.home + '/.env');
  assert.strictEqual(L.mergeConfig({}, '/x/repo/desktop', {}).workDir, path.resolve('/x/repo'));
  assert.ok(L.isTemporaryPlace('/Volumes/Arthur/Arthur.app/Contents/MacOS/Electron'));
  assert.ok(L.isTemporaryPlace('/private/var/folders/a/AppTranslocation/B/d/Arthur.app/Contents/MacOS/Electron'));
  assert.ok(!L.isTemporaryPlace('/Applications/Arthur.app/Contents/MacOS/Electron'));
});

test('the secret file keeps every line that was not changed', () => {
  const before = '# note\nGROQ_API_KEY=\n# MODEL=x\nHOME_CITY=New Delhi\n';
  const after = L.writeEnv(before, { GROQ_API_KEY: ' gsk_1 ', TEAM_ROLES: 'asha=founder' });
  assert.strictEqual(after, '# note\nGROQ_API_KEY=gsk_1\n# MODEL=x\nHOME_CITY=New Delhi\nTEAM_ROLES=asha=founder\n');
  assert.deepStrictEqual(L.readEnv(after), { GROQ_API_KEY: 'gsk_1', HOME_CITY: 'New Delhi', TEAM_ROLES: 'asha=founder' });
  assert.ok(L.writeEnv('A=1\r\nB=2\r\n', { A: '3' }).startsWith('A=3\r\nB=2'));
  assert.throws(() => L.writeEnv(before, { GROQ_API_KEY: 'a\nDASHBOARD_SECRET=x' }));
});

test('the settings window changes known keys only and never sees a secret', () => {
  assert.deepStrictEqual(L.envChanges({ GROQ_API_KEY: 'k', GEMINI_API_KEY: ' ', MISTRAL_API_KEY: '-', DASHBOARD_SECRET: 'x', ANTHROPIC_API_KEY: 'x' }), { GROQ_API_KEY: 'k', MISTRAL_API_KEY: '' });
  const s = L.envState({ GROQ_API_KEY: 'gsk_1', HOME_CITY: 'Pune' });
  assert.deepStrictEqual(s.GROQ_API_KEY, { set: true });
  assert.deepStrictEqual(s.HOME_CITY, { set: true, value: 'Pune' });
  assert.ok(!JSON.stringify(s).includes('gsk_1'));
});

test('sign-in names, invite codes and links a tool printed', () => {
  assert.strictEqual(L.accountId('  Zoë Example'), 'zoe');
  assert.strictEqual(L.accountId('ध्रुव'), 'founder');
  assert.throws(() => L.checkedAccount('two words'));
  assert.strictEqual(L.inviteCode('Open this once: http://localhost:8000/login?invite=ab_C-9\n'), 'ab_C-9');
  assert.strictEqual(L.tailscaleLink('Get it from https://tailscale.com/download, sign in'), 'https://tailscale.com/download');
  assert.strictEqual(L.tailscaleLink('see https://tailscale.com.evil.example/x'), '');
});

test('the wake word line says what is wrong', () => {
  assert.match(L.wakeLine(null), /^NOT YET/);
  assert.match(L.wakeLine({ mic: false, engine: 'vosk' }), /switched off/);
  assert.match(L.wakeLine({ mic: true, engine: 'none' }), /hotkey/);
  assert.match(L.wakeLine({ mic: true, engine: 'vosk' }), /^OK/);
});
