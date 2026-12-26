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
