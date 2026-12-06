// Phone presence on A.R.T.H.U.R. Mobile (ADR-0014): the "Talk to Arthur" shortcut, screen kept on while the mic is
// armed, the approvals badge on the home-screen icon, and listening resumed when the app comes back to the front.
// Usage: python -m app.demo (AOS_PORT=8765), then: node tests/e2e/phone_presence.js <base-url> <cookie file>
const { chromium, devices } = require('playwright');
const fs = require('fs');
const BASE = process.argv[2] || 'http://127.0.0.1:8765';
const COOKIE = fs.readFileSync(process.argv[3] || '/tmp/demo/cookie', 'utf8').trim();

function fakes() {
  window.__starts = 0;
  class FakeSR { start() { window.__starts++; setTimeout(() => this.onstart && this.onstart(), 5); } abort() {} stop() {} }
  window.SpeechRecognition = FakeSR; window.webkitSpeechRecognition = FakeSR;
  window.__locks = 0; window.__badge = null;
  Object.defineProperty(navigator, 'wakeLock', { configurable: true, value: { request: async () => {
    window.__locks++; const l = new EventTarget(); l.release = async () => { window.__locks--; l.dispatchEvent(new Event('release')); }; return l; } } });
  navigator.setAppBadge = async n => { window.__badge = n; };
  navigator.clearAppBadge = async () => { window.__badge = 0; };
  navigator.mediaDevices.getUserMedia = async () => { const e = new Error('no mic in test'); e.name = 'NotFoundError'; throw e; };
  let vis = 'visible';
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => vis });
  window.__setVisible = v => { vis = v ? 'visible' : 'hidden'; document.dispatchEvent(new Event('visibilitychange')); };
}

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ...devices['Pixel 7'] });
  await ctx.addCookies([{ name: 'aos_session', value: COOKIE, domain: new URL(BASE).hostname, path: '/' }]);
  await ctx.addInitScript(fakes);
  const p = await ctx.newPage();
  const errors = []; p.on('pageerror', e => errors.push(e.message)); p.on('console', m => { if (m.type() === 'error') console.log('console:', m.text()); });
  const results = []; const check = (name, ok, extra = '') => { results.push(ok); console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${extra ? ' · ' + extra : ''}`); };
  const get = expr => p.evaluate(expr);

  await p.goto(BASE + '/api/v1/mobile/?talk=1'); await p.waitForTimeout(3500);
  check('"Talk to Arthur" shortcut starts listening', (await get(() => window.__starts)) >= 1);
  check('the address is cleaned after the shortcut', !(await get(() => location.search)));
  check('screen kept on while the mic is armed', (await get(() => window.__locks)) === 1);
  check('approvals waiting show on the app icon', (await get(() => window.__badge)) !== null, String(await get(() => window.__badge)));

  const before = await get(() => window.__starts);
  await get(() => window.__setVisible(false)); await p.waitForTimeout(300);
  check('screen lock let go in the background', (await get(() => window.__locks)) === 0);
  await get(() => window.__setVisible(true)); await p.waitForTimeout(1800);
  check('listening resumes when the app comes back', (await get(() => window.__starts)) > before);
  check('screen kept on again', (await get(() => window.__locks)) === 1);

  await p.goto(BASE + '/api/v1/mobile/?tab=approvals'); await p.waitForTimeout(2500);
  check('"Approvals" shortcut opens approvals', await p.evaluate(() => /approval/i.test(document.body.innerText)));
  const m = await (await p.request.get(BASE + '/api/v1/mobile/manifest.webmanifest')).json();
  check('the manifest offers both shortcuts', (m.shortcuts || []).length === 2);
  check('no page errors', errors.length === 0, errors.join(' | '));
  await browser.close();
  const failed = results.filter(r => !r).length;
  console.log(failed ? `${failed} FAILED` : `ALL ${results.length} PASSED`);
  process.exit(failed ? 1 : 0);
})();
