// End-to-end voice check of the command center, with a scripted microphone and speaker.
// Chrome's speech recognition and the browser voice are replaced by fakes that this script drives, so the
// wake word, turn-taking, echo filter, barge-in and the post-approval demo run without a real microphone.
// Usage: node tests/e2e/voice_flow.js <base-url> <aos_session cookie file>   (needs Playwright)
const { chromium } = require('playwright');
const fs = require('fs');
const BASE = process.argv[2] || 'http://127.0.0.1:8765';
const COOKIE = fs.readFileSync(process.argv[3] || '/tmp/demo/cookie', 'utf8').trim();

function fakes() {
  class FakeSR {
    constructor() { window.__sr = this; this.results = []; }
    start() { setTimeout(() => this.onstart && this.onstart(), 5); }
    abort() {} stop() {}
  }
  window.SpeechRecognition = FakeSR; window.webkitSpeechRecognition = FakeSR;
  window.__hear = (text, final = true, confidence = 0.93) => {
    const r = window.__sr; if (!r) return false;
    const res = [{ transcript: text, confidence: final ? confidence : 0 }]; res.isFinal = final;
    const last = r.results[r.results.length - 1];
    if (last && !last.isFinal) r.results[r.results.length - 1] = res; else r.results.push(res);
    r.onresult({ resultIndex: r.results.length - 1, results: r.results });
    return true;
  };
  window.__spoken = [];
  Object.defineProperty(window, 'speechSynthesis', { configurable: true, value: {
    speak(u) { window.__spoken.push(u.text); window.__utt = u; window.__speakTimer = setTimeout(() => u.onend && u.onend(), 2500); },
    cancel() { clearTimeout(window.__speakTimer); }, getVoices() { return []; }, onvoiceschanged: null } });
  navigator.mediaDevices.getUserMedia = async () => { const e = new Error('no mic in test'); e.name = 'NotFoundError'; throw e; };
}

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 950 } });
  await ctx.addCookies([{ name: 'aos_session', value: COOKIE, domain: new URL(BASE).hostname, path: '/' }]);
  await ctx.addInitScript(fakes);
  const p = await ctx.newPage();
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  await p.goto(BASE + '/api/v1/ui'); await p.waitForTimeout(2000);
  const orb = () => p.textContent('#orb-state-badge');
  const conv = async () => p.evaluate(() => fetch('/api/v1/live/state').then(r => r.json()).then(j => j.chat));
  const userTurns = async () => (await conv()).filter(m => m.role === 'user' && m.source === 'voice').map(m => m.text);
  const hear = (t, f = true, c = 0.93) => p.evaluate(([t, f, c]) => window.__hear(t, f, c), [t, f, c]);
  const spoken = () => p.evaluate(() => window.__spoken.slice());
  const results = []; const check = (name, ok, extra = '') => { results.push(ok); console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${extra ? ' · ' + extra : ''}`); };
  const standby = async () => { for (let i = 0; i < 40 && (await orb()) !== 'IDLE'; i++) await p.waitForTimeout(500); };

  // 1. Talk button: listens straight away, no wake word needed.
  await p.click('#btn-talk-pill'); await p.waitForTimeout(300);
  check('talk button starts listening', (await orb()) === 'LISTENING', await orb());
  await hear('what is', false); await hear('what is waiting for me');
  await p.waitForTimeout(2500);
  check('a turn without the name is sent while listening', (await userTurns()).includes('what is waiting for me'), JSON.stringify(await userTurns()));
  check('Arthur speaks the reply', (await spoken()).length >= 1, (await spoken()).slice(-1)[0]);

  // 2. Standby: room talk is ignored.
  await standby();
  check('falls back to wake-word standby', (await orb()) === 'IDLE', await orb());
  const before = (await userTurns()).length;
  await hear('my mother called about another meeting'); await p.waitForTimeout(1800);
  check('room talk without the name is ignored', (await userTurns()).length === before, JSON.stringify((await userTurns()).slice(before)) + ' orb=' + await orb());

  // 3. "Arthur, good morning": wakes, sends, answers.
  await p.waitForTimeout(3200);
  await hear('Arthur', false); await hear('Arthur good', false); await hear('Arthur, good morning');
  await p.waitForTimeout(400);
  check('wake word at the start wakes Arthur', ['LISTENING', 'WAKE_DETECTED', 'PROCESSING', 'SPEAKING'].includes(await orb()), await orb());
  await p.waitForTimeout(2500);
  check('"Arthur, good morning" is sent as "good morning"', (await userTurns()).slice(-1)[0] === 'good morning', JSON.stringify((await userTurns()).slice(-1)));
  check('Arthur greets back aloud', /good (morning|afternoon|evening)|^(morning|afternoon|evening),|at your service/i.test((await spoken()).slice(-1)[0] || ''), (await spoken()).slice(-1)[0]);

  // 4. Arthur's own voice from the speakers is not a command or a barge-in.
  const reply = (await spoken()).slice(-1)[0];
  const n4 = (await userTurns()).length;
  await p.waitForTimeout(200);
  await hear(reply.split(' ').slice(0, 8).join(' ').toLowerCase());
  await p.waitForTimeout(1500);
  check('echo of Arthur is ignored', (await userTurns()).length === n4, JSON.stringify((await userTurns()).slice(-1)));

  // 5. "good morning, Arthur": the name at the end.
  await standby();
  await p.waitForTimeout(3200);
  await hear('good morning', false); await hear('good morning, Arthur');
  await p.waitForTimeout(2500);
  check('"good morning, Arthur" wakes and is sent', (await userTurns()).slice(-1)[0] === 'good morning', JSON.stringify((await userTurns()).slice(-1)));

  // 6. Barge-in: talking over Arthur stops him and the new request goes through.
  await standby(); await p.waitForTimeout(3200);
  await hear('Arthur, what is waiting for me');
  for (let i = 0; i < 25 && (await orb()) !== 'SPEAKING'; i++) await p.waitForTimeout(200);
  const speaking = (await orb()) === 'SPEAKING';
  await hear('wait, show me my jobs instead');
  await p.waitForTimeout(300);
  check('talking over Arthur interrupts him', speaking && ['INTERRUPTED', 'LISTENING'].includes(await orb()), `${speaking} ${await orb()}`);
  await p.waitForTimeout(2000);
  check('the interrupting request is sent', /show me my jobs instead/.test((await userTurns()).slice(-1)[0] || ''), JSON.stringify((await userTurns()).slice(-1)));

  // 7. The demo: ask for a post by voice, get the approval card.
  await standby(); await p.waitForTimeout(3200);
  await hear('Arthur, make an instagram post about our robotics club winning the regional final');
  await p.waitForTimeout(3500);
  const card = await p.$('#workspace-root [data-talk-apr="approve"]');
  check('voice request for a post shows an approval card', !!card);
  const said = (await spoken()).slice(-1)[0] || '';
  check('Arthur says it is ready for approval', /approv/i.test(said), said);
  const caption = await p.textContent('#workspace-root');
  check('the card holds the caption and hashtags', /#\w+/.test(caption));
  await p.screenshot({ path: '/tmp/shots/voice-approval.png' });
  if (card) { await card.click(); await p.waitForTimeout(1500); }
  check('approving from the card works', !(await p.$('#workspace-root [data-talk-apr="approve"]')));

  // 8. Confidence before acting (ADR-0013): an unsure wake is checked with "Did you call me?".
  await standby(); await p.waitForTimeout(3200);
  const n8 = (await userTurns()).length;
  await hear('hey author, show me my reminders', true, 0.8);
  await p.waitForTimeout(2200);
  check('an unsure wake is not acted on', (await userTurns()).length === n8, JSON.stringify((await userTurns()).slice(n8)));
  check('Arthur asks "Did you call me?"', /did you call me/i.test((await spoken()).slice(-1)[0] || ''), (await spoken()).slice(-1)[0]);
  await p.waitForTimeout(2800);
  await hear('yes');
  await p.waitForTimeout(2500);
  check('"yes" sends the original request', /show me my reminders/.test((await userTurns()).slice(-1)[0] || ''), JSON.stringify((await userTurns()).slice(-1)));

  // 9. A "no" drops it; a mumble below the floor is ignored without a question.
  await standby(); await p.waitForTimeout(3200);
  const n9 = (await userTurns()).length;
  await hear('Arthur, delete the drafts', true, 0.65);
  await p.waitForTimeout(2200);
  check('a medium-confidence wake asks first', /did you call me/i.test((await spoken()).slice(-1)[0] || ''), (await spoken()).slice(-1)[0]);
  await p.waitForTimeout(2800);
  await hear('no');
  await p.waitForTimeout(2500);
  check('"no" drops it', (await userTurns()).length === n9, JSON.stringify((await userTurns()).slice(n9)));
  await standby(); await p.waitForTimeout(3200);
  const s9 = (await spoken()).length;
  await hear('hey author send it', true, 0.4);
  await p.waitForTimeout(2500);
  check('a low-confidence wake is ignored quietly', (await userTurns()).length === n9 && (await spoken()).length === s9 && (await orb()) === 'IDLE', await orb());
  const log = await p.evaluate(() => fetch('/api/v1/live/wake/log').then(r => r.json()));
  check('every wake decision is logged with its scores', log.entries.length >= 5 && log.entries.every(e => typeof e.confidence === 'number'), String(log.entries.length));

  check('no page errors', !errors.length, errors.join(' | '));
  console.log(`${results.filter(Boolean).length}/${results.length} passed`);
  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
})();
