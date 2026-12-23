// End-to-end check of A.R.T.H.U.R. Mobile (ADR-0011) at phone size, against the demo server's synthetic data.
// Speech recognition and the phone's voice are fakes this script drives, so the wake word and turn-taking run
// without a real microphone. Every action goes to the real server: talk, approve, reject, away mode, kill switch.
// Usage: python -m app.demo (AOS_PORT=8765), then: node tests/e2e/mobile_flow.js <base-url> <aos_session cookie file>
const { chromium, devices } = require('playwright');
const fs = require('fs');
const BASE = process.argv[2] || 'http://127.0.0.1:8765';
const COOKIE = fs.readFileSync(process.argv[3] || '/tmp/demo/cookie', 'utf8').trim();

function fakes() {
  class FakeSR {
    constructor() { window.__sr = this; this.results = []; }
    start() {} abort() {} stop() {}
  }
  window.SpeechRecognition = FakeSR; window.webkitSpeechRecognition = FakeSR;
  window.__hear = (text, confidence = 0.93) => {
    const r = window.__sr; if (!r) return false;
    const res = [{ transcript: text, confidence }]; res.isFinal = true; r.results.push(res);
    r.onresult({ resultIndex: r.results.length - 1, results: r.results });
    return true;
  };
  window.__spoken = [];
  Object.defineProperty(window, 'speechSynthesis', { configurable: true, value: {
    speak(u) { window.__spoken.push(u.text); window.__speakTimer = setTimeout(() => u.onend && u.onend(), 1500); },
    cancel() { clearTimeout(window.__speakTimer); }, getVoices() { return []; }, onvoiceschanged: null } });
}

let failed = 0;
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) failed++; }

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ...devices['Pixel 7'], deviceScaleFactor: 1 });
  await ctx.addCookies([{ name: 'aos_session', value: COOKIE, domain: new URL(BASE).hostname, path: '/' }]);
  await ctx.addInitScript(fakes);
  const p = await ctx.newPage();
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  const outside = []; p.on('request', r => { if (!r.url().startsWith(BASE) && !r.url().startsWith('blob:' + BASE)) outside.push(r.url()); });
  const state = () => p.evaluate(() => fetch('/api/v1/live/state').then(r => r.json()));
  const toast = () => p.textContent('#mob-toast');

  await p.goto(BASE + '/api/v1/mobile/'); await p.waitForTimeout(2000);
  const pending0 = (await state()).requests.filter(r => r.status === 'pending').length;
  check((await p.textContent('[data-mtab="approvals"]')).includes(String(pending0)), `approvals badge shows ${pending0}`);
  check((await p.textContent('#mob-operator')).trim().length > 0, 'operator name from the sign-in');

  // Typing to Arthur goes through /dashboard/talk.
  await p.fill('#mob-home-input', 'what is waiting for me?'); await p.click('#mob-home-cmd button[type=submit]');
  await p.waitForTimeout(2500);
  await p.click('[data-mtab="chat"]'); await p.waitForTimeout(300);
  const chat = await p.textContent('#mob-root');
  check(chat.includes('what is waiting for me?') && (chat.match(/A\.R\.T\.H\.U\.R\. ·/g) || []).length >= 2, 'typed message answered in chat');

  // Voice: tap the core, say the wake word and a command, Arthur answers aloud, then a follow-up without the name.
  await p.click('[data-mtab="core"]'); await p.waitForTimeout(400);
  await p.click('#mob-orb-host'); await p.waitForTimeout(200);
  check((await p.textContent('#mob-orb-badge')).includes('LISTENING'), 'tapping the core starts listening');
  await p.evaluate(() => { window.__heardAt = Date.now(); }); await p.waitForTimeout(10500);   // let the window close
  check((await p.textContent('#mob-orb-detail')).includes('SAY "ARTHUR"'), 'standby after the listening window');
  await p.evaluate(() => { window.__spoken = []; });
  await p.evaluate(() => window.__hear('good morning everyone'));
  await p.waitForTimeout(3500);                                   // room talk is kept ~3s in case the name follows
  check((await p.evaluate(() => window.__spoken.length)) === 0, 'talk in the room without the name is ignored');
  await p.evaluate(() => window.__hear('Arthur, what is waiting for me'));
  await p.waitForTimeout(3500);
  const spoken = await p.evaluate(() => window.__spoken.slice());
  check(spoken.length === 1, 'wake word + command: Arthur answers aloud');
  const conv = await p.evaluate(() => JSON.parse(sessionStorage.getItem('arthur_mobile_conv') || '[]'));
  check(conv.some(m => m.role === 'user' && m.text === 'what is waiting for me' && m.source === 'voice'), 'name stripped before sending');
  await p.evaluate(() => window.__hear(window.__spoken[0]));     // his own voice from the speaker
  await p.waitForTimeout(1500);
  check((await p.evaluate(() => window.__spoken.length)) === 1, 'echo of his own voice is not a command');
  // Confidence before acting (ADR-0013): wait for standby, then an unsure wake gets "Did you call me?".
  await p.waitForTimeout(10500);
  await p.evaluate(() => window.__hear('hey author, show me my reminders', 0.8));
  await p.waitForTimeout(3500);
  const asked = await p.evaluate(() => window.__spoken.slice(-1)[0] || '');
  check(/did you call me/i.test(asked), 'an unsure wake asks "Did you call me?" first: ' + asked);
  await p.waitForTimeout(1500);
  await p.evaluate(() => window.__hear('yes'));
  await p.waitForTimeout(3500);
  const conv2 = await p.evaluate(() => JSON.parse(sessionStorage.getItem('arthur_mobile_conv') || '[]'));
  check(conv2.some(m => m.role === 'user' && m.text === 'show me my reminders'), '"yes" sends the original request');
  await p.click('#mob-orb-host'); await p.click('#mob-orb-host'); await p.waitForTimeout(300);

  // Approve one and reject one, through the real desk.
  await p.click('[data-mtab="approvals"]'); await p.waitForTimeout(400);
  const before = (await state()).requests.filter(r => r.status === 'pending').map(r => r.id);
  await p.click('[data-mapp="APPROVE"]'); await p.waitForTimeout(1500);
  await p.click('[data-mapp="REJECT"]'); await p.waitForTimeout(1500);
  const after = (await state()).requests;
  const decided = after.filter(r => before.includes(r.id) && r.status !== 'pending').map(r => r.status);
  check(decided.includes('approved') && decided.includes('rejected'), 'approve and reject reach the approval desk: ' + decided.join(','));
  check((await p.textContent('[data-mtab="approvals"]')).includes(String(before.length - 2)) || before.length - 2 === 0, 'badge follows the live count');

  // Away mode on and off from Operations.
  await p.click('[data-mtab="menu"]'); await p.click('[data-menu-go="operations"]'); await p.waitForTimeout(500);
  await p.click('#away-form button[type=submit]'); await p.waitForTimeout(1500);
  check((await state()).away.on === true, 'away mode on');
  await p.click('#btn-away-off'); await p.waitForTimeout(1500);
  check((await state()).away.on === false, 'away mode off');

  // Kill switch from the menu, then restore from the strip.
  await p.click('[data-mtab="menu"]'); await p.click('#btn-menu-kill'); await p.waitForTimeout(1500);
  check((await state()).kill_switches.length > 0 && !(await p.isHidden('#mob-alert-strip')), 'kill switch halts and shows the strip');
  check((await p.textContent('#mob-status-pill')).includes('HALTED'), 'status pill says HALTED');
  await p.click('#btn-mob-restore'); await p.waitForTimeout(1500);
  check((await state()).kill_switches.length === 0 && await p.isHidden('#mob-alert-strip'), 'restore resumes');

  // Voice model: shown honestly (not running in the demo) and saved on the server.
  await p.click('[data-mtab="menu"]'); await p.click('[data-menu-go="settings"]'); await p.waitForTimeout(400);
  check((await p.textContent('#mob-tts')).includes('not running'), 'local voices say when they are not running');
  await p.selectOption('#mob-tts', 'kokoro-82m'); await p.waitForTimeout(1200);
  const prefs = await p.evaluate(() => fetch('/api/v1/live/prefs').then(r => r.json()));
  check(prefs.prefs.ttsEngine === 'kokoro-82m', 'voice choice saved for this person');
  await p.selectOption('#mob-tts', 'chatterbox-turbo'); await p.waitForTimeout(800);

  // Account sheet and team: the shared sign-in API (ADR-0012).
  await p.click('[data-mtab="menu"]'); await p.click('[data-menu-go="team"]'); await p.waitForTimeout(800);
  check((await p.textContent('#mob-root')).includes('YOU'), 'team lists the signed-in person');
  await p.click('[data-mtab="menu"]'); await p.click('#btn-menu-gaze'); await p.waitForTimeout(1000);
  const acct = await p.textContent('#detail-sheet-panel');
  check(acct.includes('FACE SIGN-IN') && acct.includes('PASSKEYS') && acct.includes('SIGNED IN ON'), 'Gaze / login opens the real account sheet');
  await p.click('#acct-out'); await p.waitForTimeout(1200);
  check(p.url().includes('/login?next='), 'sign out goes to the shared sign-in page: ' + p.url());
  const back = await (await ctx.request.get(BASE + '/api/v1/live/state')).status();
  check(back === 401, 'the session really ended');

  check(errors.length === 0, 'no page errors ' + JSON.stringify(errors));
  check(outside.length === 0, 'nothing loaded from outside ' + JSON.stringify(outside));
  await browser.close();
  console.log(failed ? `${failed} FAILED` : 'ALL PASSED');
  process.exit(failed ? 1 : 0);
})();
