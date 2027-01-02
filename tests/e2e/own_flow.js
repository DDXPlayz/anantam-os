// End-to-end check of designs people upload themselves, and the schedule (ADR-0034), on a computer and a phone.
// Drawn pictures only. Nothing is sent or posted. The design pack isn't needed: any folder name will do.
// Usage: python -m tests.e2e.studio_preview 8792 /tmp/own-cookie /tmp/no-pack
//        node tests/e2e/own_flow.js http://127.0.0.1:8792 /tmp/own-cookie [folder for screenshots]
const { chromium, devices } = require('playwright');
const fs = require('fs'), path = require('path');
const BASE = process.argv[2] || 'http://127.0.0.1:8792', FILE = process.argv[3] || '/tmp/own-cookie', OUT = process.argv[4];
const FOUNDER = fs.readFileSync(FILE, 'utf8').trim(), DESIGNER = fs.readFileSync(FILE + '.designer', 'utf8').trim();

let failed = 0;
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) failed++; }

(async () => {
  const browser = await chromium.launch(), errors = [];
  const open = async (cookie, options, url) => {
    const ctx = await browser.newContext(Object.assign({ timezoneId: 'America/New_York' }, options));      // times are IST wherever the person is
    await ctx.addCookies([{ name: 'aos_session', value: cookie, domain: new URL(BASE).hostname, path: '/' }]);
    const p = await ctx.newPage();
    p.on('pageerror', e => errors.push(e.message));
    p.on('dialog', d => d.accept());
    await p.goto(BASE + url); await p.click('[data-nav="social"], [data-mtab="social"]'); await p.waitForSelector('[data-a="tab"]');
    return p;
  };
  const shot = async (p, name) => { if (OUT) { await p.waitForTimeout(400); await p.screenshot({ path: path.join(OUT, name + '.png') }); } };
  const fits = async (p, where) => check(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `nothing runs off the side: ${where}`);
  const api = (p, url) => p.evaluate(u => fetch(u).then(r => r.json()), '/api/v1/studio' + url);
  const tab = async (p, k) => { await p.click(`[data-a="tab"][data-tab="${k}"]`); await p.waitForTimeout(700); };
  const until = async (what, test) => { for (let i = 0; i < 40; i++) { if (await test()) { check(true, what); return; } await new Promise(r => setTimeout(r, 500)); } check(false, what); };
  const day = n => new Date(Date.now() + 330 * 60000 + n * 86400000).toISOString().slice(0, 10);
  // A poster, drawn by the browser itself.
  const maker = await (await browser.newContext({ viewport: { width: 1080, height: 1350 } })).newPage();
  const poster = async (words, colour) => {
    await maker.setContent(`<body style="margin:0;height:1350px;background:${colour};color:#fff;font:900 190px sans-serif;display:flex;align-items:center;padding:80px;box-sizing:border-box">${words}</body>`);
    return { name: words.toLowerCase().replace(/\W+/g, '-') + '.png', mimeType: 'image/png', buffer: await maker.screenshot() };
  };

  // ---------- the designer, on a computer ----------
  const d = await open(DESIGNER, { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 }, '/api/v1/ui');
  await d.waitForSelector('[data-own]', { state: 'attached' });
  const tabs = await d.$$eval('[data-a="tab"]', l => l.map(b => b.dataset.tab));
  check(tabs[0] === 'upload' && !tabs.includes('photos') && !tabs.includes('create'), 'a designer starts on uploading, and has no photo library');
  await d.setInputFiles('[data-own]', [await poster('Kites fly on Sunday', '#8d1020'), await poster('Bring string', '#14161c')]);
  await until('both pictures are added', async () => await d.locator('[data-a="own-out"]').count() === 2);
  await d.click('[data-a="own-move"][data-i="1"][data-by="-1"]'); await d.click('[data-a="own-move"][data-i="0"][data-by="1"]');
  await d.fill('[data-o="title"]', 'Kite day poster'); await d.fill('[data-o="caption"]', 'Come and fly one with us.');
  await d.fill('[data-o="post_at"]', day(3) + 'T18:30');
  await shot(d, '1-upload'); await fits(d, 'upload');
  await d.click('[data-form="own"] button[type="submit"]');
  await d.waitForSelector('#studio-overlay [data-a="send"]:not([disabled])', { timeout: 20000 });
  check(await d.locator('#studio-overlay [data-a="page"]').count() === 2, 'the finished post shows both pages');
  check(await d.locator('#studio-overlay [data-a="another"], #studio-overlay [data-w="ground"]').count() === 0, 'nothing offers to redraw it');
  check(await d.inputValue('#studio-overlay [data-w="post_at"]') === day(3) + 'T18:30', 'the time is the one typed, in IST');
  // The basic face finder takes the "ay" of Sunday for a face, so this is also the check that a designer can put it right.
  if (await d.locator('#studio-overlay [data-say="not_faces"]').count()) {
    await d.click('#studio-overlay [data-say="not_faces"]'); await d.click('[role="alertdialog"] [data-y]');
    await until('lettering taken for a face shows again', async () => { const x = (await api(d, '/drafts')).drafts[0]; return x.stage === 'ready' && !x.blurred; });
    await d.waitForSelector('#studio-overlay [data-a="send"]:not([disabled])');
  }
  await shot(d, '2-ready-to-send');
  await d.setInputFiles('#studio-overlay [data-own-new]', [await poster('Kites fly this Sunday', '#1d3f8a')]);
  await until('a new version takes its place', async () => { const x = (await api(d, '/drafts')).drafts[0]; return x.stage === 'ready' && x.files.length === 1; });
  await d.waitForSelector('#studio-overlay [data-a="send"]:not([disabled])');
  await d.click('#studio-overlay [data-a="send"]'); await d.waitForTimeout(600);
  if (await d.locator('[role="alertdialog"] [data-y]').count()) { check(true, 'sending something partly hidden asks first'); await d.click('[role="alertdialog"] [data-y]'); }
  await until('it is waiting for approval', async () => (await api(d, '/drafts')).drafts[0].stage === 'waiting');
  await d.waitForTimeout(500);
  check(await d.locator('#studio-overlay [data-a="approve"], #studio-overlay [data-form="move"]').count() === 0, 'the designer can neither approve nor move it');

  // ---------- the founder ----------
  const f = await open(FOUNDER, { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 }, '/api/v1/ui');
  await tab(f, 'schedule'); await shot(f, '3-schedule');
  check(/DESIGNED BY MEERA/.test(await f.innerText('#social-studio')) && /18:30/.test(await f.innerText('#social-studio')), 'the schedule says who designed it and when it goes out');
  await f.click('[data-a="moving"]'); await f.fill('[data-form="move"] [name="at"]', day(4) + 'T09:15'); await f.click('[data-form="move"] [type="submit"]');
  await until('the founder moved it from the schedule', async () => /09:15/.test(await f.innerText('#social-studio')));
  await f.click('[data-a="open-draft"]'); await f.waitForSelector('#studio-overlay [data-a="approve"]'); await shot(f, '4-approve');
  await f.click('#studio-overlay [data-a="approve"]');
  await until('approved, and planned for the new time', async () => { const x = (await api(f, '/drafts')).drafts[0]; return x.stage === 'planned' && new Date(x.post_at).getTime() === Date.parse(day(4) + 'T09:15:00+05:30'); });

  // ---------- the designer, on a phone ----------
  const m = await open(DESIGNER, devices['iPhone 13'], '/api/v1/mobile/');
  await m.setInputFiles('[data-own]', [await poster('New term', '#0f5a3c')]);
  await until('a picture is added on the phone', async () => await m.locator('[data-a="own-out"]').count() === 1);
  await shot(m, '5-phone-upload'); await fits(m, 'upload on a phone');
  await m.fill('[data-o="title"]', 'New term'); await m.fill('[data-o="caption"]', 'We are back.');
  await m.click('[data-form="own"] button[type="submit"]'); await m.waitForSelector('#studio-overlay [data-a="send"]:not([disabled])', { timeout: 20000 });
  await shot(m, '6-phone-ready'); await fits(m, 'one design on a phone');
  await m.click('#studio-overlay [data-a="send"]'); await m.waitForTimeout(800); await m.click('#studio-overlay [data-a="close"]');
  await tab(m, 'schedule'); await shot(m, '7-phone-schedule'); await fits(m, 'the schedule on a phone');
  check((await api(m, '/schedule')).posts.length === 2, 'both posts are on the schedule');

  check(!errors.length, 'no script errors' + (errors.length ? ': ' + errors.join(' | ') : ''));
  await browser.close();
  console.log(failed ? `${failed} FAILED` : 'ALL PASSED'); process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
