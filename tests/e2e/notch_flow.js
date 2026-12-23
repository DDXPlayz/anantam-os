// End-to-end check of the desktop notch pop-up (ADR-0014) against the real server, without Electron.
// The desktop bridge (window.arthurDesktop) is replaced by a fake that this script drives with the same events the
// wake service sends; the recording goes to the real /dashboard/talk/voice and the reply comes from the Dispatcher.
// Usage: node tests/e2e/notch_flow.js <base-url> <cookie file> [screenshot dir]   (needs Playwright)
const { chromium } = require('playwright');
const fs = require('fs');
const BASE = process.argv[2] || 'http://127.0.0.1:8790';
const COOKIE = fs.readFileSync(process.argv[3] || '/tmp/notch-cookie', 'utf8').trim();
const SHOTS = process.argv[4] || '';

function fakeBridge() {
  window.__calls = []; window.__spoken = [];
  window.arthurDesktop = {
    onEvent: fn => { window.__fire = fn; },
    utterance: async id => { window.__calls.push(['utterance', id]); return new Uint8Array([82, 73, 70, 70, 0, 0, 0, 0]); },
    setMic: on => window.__calls.push(['mic', on]),
    confirm: a => window.__calls.push(['confirm', a]),
    speaking: on => window.__calls.push(['speaking', on]),
    openCenter: p => window.__calls.push(['center', p || '']),
    hide: () => window.__calls.push(['hide']),
  };
  Object.defineProperty(window, 'speechSynthesis', { configurable: true, value: {
    speak(u) { window.__spoken.push(u.text); setTimeout(() => u.onend && u.onend(), 50); }, cancel() {}, getVoices() { return []; } } });
}

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 520, height: 260 }, deviceScaleFactor: SHOTS ? 2 : 1 });
  await ctx.addCookies([{ name: 'aos_session', value: COOKIE, domain: new URL(BASE).hostname, path: '/' }]);
  await ctx.addInitScript(fakeBridge);
  const p = await ctx.newPage();
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  await p.goto(BASE + '/api/v1/desktop/notch');
  await p.addStyleTag({ content: 'html{background:#2b2d33 !important}' });   // stand-in desktop behind the notch
  await p.waitForTimeout(500);
  const fire = ev => p.evaluate(ev => window.__fire(ev), ev);
  const label = () => p.textContent('#label');
  const text = () => p.textContent('#text');
  const shown = () => p.evaluate(() => document.getElementById('notch').classList.contains('show'));
  const calls = () => p.evaluate(() => window.__calls.slice());
  const results = []; const check = (name, ok, extra = '') => { results.push(ok); console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${extra ? ' · ' + extra : ''}`); };
  const shot = async name => { if (SHOTS) { await p.waitForTimeout(400); await p.screenshot({ path: `${SHOTS}/${name}.png` }); } };

  await fire({ type: 'hello', mic: true, state: 'idle' });
  check('hidden until Arthur is called', !(await shown()));

  await fire({ type: 'wake', confidence: 0.93, engine: 'openwakeword', said: '' });
  check('wake drops the notch and listens', (await shown()) && (await label()) === 'LISTENING', await label());
  await shot('1-listening');

  await fire({ type: 'utterance', id: 'abc123def456', seconds: 1.8 });
  for (let i = 0; i < 30 && (await label()) !== 'REPLY'; i++) await p.waitForTimeout(200);
  const said = await text();
  check('the command goes to the real server and the reply shows', (await label()) === 'REPLY' && said.length > 0, said.slice(0, 80));
  check('what was heard is shown', (await p.textContent('#heard')).includes('what is waiting for me'));
  check('the reply is spoken', (await p.evaluate(() => window.__spoken.length)) >= 1);
  for (let i = 0; i < 20 && !(await calls()).some(x => x[0] === 'speaking' && x[1] === false); i++) await p.waitForTimeout(100);
  const c = await calls();
  check('the recording was fetched once', c.filter(x => x[0] === 'utterance').length === 1);
  check('the wake service is told while Arthur speaks', c.some(x => x[0] === 'speaking' && x[1] === true) && c.some(x => x[0] === 'speaking' && x[1] === false));
  await shot('2-reply');

  await fire({ type: 'maybe', confidence: 0.64 });
  check('unsure: asks before acting', (await text()) === 'Did you call me?' && (await label()) === '64% SURE', await label());
  await shot('3-did-you-call-me');
  await p.click('#buttons button.primary');
  check('Yes goes back to the gate', (await calls()).some(x => x[0] === 'confirm' && x[1] === 'yes'));

  await fire({ type: 'mic', on: false, mic: false });
  check('mic off is obvious', (await label()) === 'MIC OFF' && (await p.textContent('#mic')) === 'MIC OFF');
  await shot('4-mic-off');
  await p.click('#mic');
  check('the notch button turns the mic back on', (await calls()).some(x => x[0] === 'mic' && x[1] === true));

  // Signed out: the notch offers sign-in instead of failing quietly.
  await ctx.clearCookies();
  await p.reload(); await p.waitForTimeout(400);
  await fire({ type: 'utterance', id: 'fff000fff000', seconds: 1 });
  for (let i = 0; i < 20 && (await label()) !== 'SIGN IN'; i++) await p.waitForTimeout(150);
  check('signed out: asks to sign in', (await label()) === 'SIGN IN', await label());

  check('no page errors', errors.length === 0, errors.join(' | '));
  await browser.close();
  const failed = results.filter(r => !r).length;
  console.log(failed ? `${failed} FAILED` : `ALL ${results.length} PASSED`);
  process.exit(failed ? 1 : 0);
})();
