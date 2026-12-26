// End-to-end check of the Social Studio (ADR-0018, ADR-0020) with the real design pack, on a computer and a phone.
// Synthetic pictures only. Nothing is sent or posted, and the Claude designer is never used.
// Usage: python -m tests.e2e.studio_preview 8791 /tmp/studio-cookie <design pack folder>
//        node tests/e2e/studio_flow.js http://127.0.0.1:8791 /tmp/studio-cookie [folder for screenshots]
const { chromium, devices } = require('playwright');
const fs = require('fs'), path = require('path');
const BASE = process.argv[2] || 'http://127.0.0.1:8791', FILE = process.argv[3] || '/tmp/studio-cookie', OUT = process.argv[4];
const COOKIE = fs.readFileSync(FILE, 'utf8').trim(), PHOTOS = fs.readFileSync(FILE + '.photos', 'utf8').trim();

let failed = 0;
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) failed++; }

(async () => {
  const browser = await chromium.launch();
  const errors = [], outside = [];
  const open = async (options, url) => {
    const ctx = await browser.newContext(options);
    await ctx.addCookies([{ name: 'aos_session', value: COOKIE, domain: new URL(BASE).hostname, path: '/' }]);
    const p = await ctx.newPage();
    p.on('pageerror', e => errors.push(e.message));
    p.on('request', r => { if (!r.url().startsWith(BASE) && !/^(blob|data):/.test(r.url())) outside.push(r.url()); });
    await p.goto(BASE + url); await p.waitForTimeout(1500);
    return p;
  };
  const shot = async (p, name, full) => { if (OUT) await p.screenshot({ path: path.join(OUT, name + '.png'), fullPage: !!full }); };
  const fits = async (p, where) => check(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `nothing runs off the side: ${where}`);
  const api = (p, url) => p.evaluate(u => fetch(u).then(r => r.json()), '/api/v1/studio' + url);
  const until = async (p, what, test, seconds = 90) => {
    for (let i = 0; i < seconds * 2; i++) { if (await test()) { check(true, what); return true; } await p.waitForTimeout(500); }
    check(false, what + ` (waited ${seconds}s)`); return false;
  };
  const tab = async (p, k) => { await p.click(`[data-a="tab"][data-tab="${k}"]`); await p.waitForTimeout(700); };
  const draft = async p => (await api(p, '/drafts')).drafts[0];

  // ---------- on a computer ----------
  const p = await open({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 }, '/api/v1/ui');
  await p.click('[data-nav="social"]'); await p.waitForSelector('[data-a="tab"]');
  await tab(p, 'photos');
  await p.setInputFiles('input[data-files]:not([webkitdirectory])', fs.readdirSync(PHOTOS).map(f => path.join(PHOTOS, f)));
  await until(p, 'twelve photos added and looked at', async () => { const c = (await api(p, '/overview')).progress.counts; return !c.waiting && c.kept + c.check >= 10; });
  await tab(p, 'create');
  await p.fill('[data-f="brief"]', 'Racer building day at Sector 15, 24 students, 5 December');
  await p.fill('[data-f="count"]', '4');
  await p.click('details summary:has-text("Write the words yourself")');
  await p.fill('[data-f="headline"]', 'We built racers today');
  await p.click('text=MAKE IT');
  await until(p, 'the post is drawn by the design pipeline', async () => { const d = await draft(p); return d && d.stage === 'ready' && d.boards.length && d.made_with !== 'plain'; });
  await p.waitForSelector('[data-part="picture"] img'); await p.waitForTimeout(3000);
  const first = await draft(p);
  check(/Arthur picked it/.test(await p.textContent('[data-part="picture"]')), 'it says why this design was picked');
  await shot(p, 'post-computer');

  await p.click('[data-a="options"]');
  // What is typed while designs arrive must stay typed.
  await p.fill('[data-w="detail"]', '24 | students');
  await until(p, 'every design is tried', async () => { const d = await draft(p); return d.options && !d.options.left; }, 180);
  await p.waitForTimeout(3500);
  const all = (await draft(p)).options.items;
  check(all.length >= 9, `${all.length} designs to pick from`);
  check(await p.inputValue('[data-w="detail"]') === '24 | students', 'typing survived the pictures arriving');
  await p.locator('[data-part="options"]').scrollIntoViewIfNeeded(); await p.waitForTimeout(800);
  await shot(p, 'every-design-computer');
  await p.fill('[data-w="detail"]', first.detail || '');
  const other = all.find(x => x.layout !== first.made_with && !x.problems.length);
  await p.click(`[data-a="use-design"][data-layout="${other.layout}"]`);
  await until(p, `the ${other.layout} design is used`, async () => { const d = await draft(p); return d.stage === 'ready' && d.made_with === other.layout; });
  await p.waitForTimeout(3000);
  await p.click(`[data-a="compare"][data-rev="${first.rev}"]`); await p.waitForTimeout(800);
  check((await p.textContent('[data-part="versions"]')).includes('Then'), 'the first version shows beside this one');
  await p.locator('[data-part="versions"]').scrollIntoViewIfNeeded(); await shot(p, 'versions-computer');
  await p.click(`[data-a="go-back"][data-rev="${first.rev}"]`);
  await until(p, 'going back brings the first design back', async () => (await draft(p)).made_with === first.made_with);
  await p.waitForTimeout(1000);

  await p.click('[data-a="verdict"][data-v="needs changes"]');
  await p.selectOption('[data-r="about"]', { index: 1 });
  await p.fill('[data-r="words"]', 'the words could be bigger'); await p.selectOption('[data-r="score"]', '6');
  await p.locator('[data-part="review"]').scrollIntoViewIfNeeded(); await shot(p, 'review-computer');
  await p.click('text=SAVE REVIEW');
  await until(p, 'the review is saved', async () => (await draft(p)).reviews.length === 1, 20);
  await p.waitForTimeout(1000); await p.keyboard.press('Escape'); await p.waitForTimeout(500);
  if (await p.locator('[data-a="close"]').count()) await p.locator('[data-a="close"]').first().click();

  await tab(p, 'designs'); await p.waitForSelector('[data-a="judge"]', { timeout: 20000 });
  const n = await p.locator('[data-a="judge"][data-keep]').count();
  check(await p.locator('text=Not drawn yet').count() === 0, 'every design shows a picture');
  check(n === 11, `${n} designs listed`);
  check((await p.textContent('body')).includes('the words could be bigger'), 'what was said is listed as learned');
  await p.waitForTimeout(1500); await shot(p, 'designs-computer', true); await fits(p, 'designs, computer');
  const names = await p.$$eval('[data-a="judge"][data-keep]', l => l.map(b => b.dataset.id));
  await p.click(`[data-a="judge"][data-keep][data-id="${names[0]}"]`);
  await until(p, 'KEEP is remembered', async () => (await api(p, '/designs')).layouts.find(x => x.id === names[0]).status === 'approved', 25);
  await p.locator(`[data-a="judge"]:not([data-keep])[data-id="${names[1]}"]`).click();
  await p.click('[role="alertdialog"] [data-y]');
  await until(p, 'DROP is remembered', async () => (await api(p, '/designs')).layouts.find(x => x.id === names[1]).status === 'rejected', 25);
  await tab(p, 'setup'); await p.waitForTimeout(800); await shot(p, 'setup-computer', true); await fits(p, 'setup, computer');

  // ---------- a post asked for in chat ----------
  const before = (await api(p, '/drafts')).drafts.length;
  await p.evaluate(async () => {
    const csrf = (await fetch('/api/v1/live/state').then(r => r.json())).csrf || '';
    return fetch('/dashboard/talk', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF': csrf }, body: JSON.stringify({ text: 'make a post about our wind tunnel test at Sector 15' }) }).then(r => r.text());
  }).then(t => console.log('     Arthur said: ' + t.slice(0, 260)));
  await until(p, 'a post asked for in chat is drawn by the pipeline', async () => { const l = (await api(p, '/drafts')).drafts; return l.length > before && l[0].boards.length && l[0].made_with !== 'plain' && l[0].stage !== 'making'; }, 60);
  const asked = (await api(p, '/drafts')).drafts[0];
  check(/Sector 15$/.test(asked.headline), `with a whole headline: ${asked.headline}`);
  check(asked.stage === 'waiting', `and it waits for approval (${asked.stage})`);

  // ---------- on a phone ----------
  const m = await open({ ...devices['Pixel 7'] }, '/api/v1/mobile/');
  await m.click('[data-mtab="social"]'); await m.waitForSelector('[data-a="tab"]'); await m.waitForTimeout(1500);
  for (const k of ['create', 'photos', 'posts', 'grid', 'designs', 'people', 'setup']) {
    await tab(m, k); await m.waitForTimeout(1200);
    check(await m.$eval('[data-a="tab"][aria-selected="true"]', b => { const r = b.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; }), `the ${k} tab shows on the bar`);
    await shot(m, 'phone-' + k); await fits(m, k + ', phone');
  }
  await tab(m, 'posts'); await m.locator(`[data-a="open-draft"][data-id="${first.id}"]`).first().click(); await m.waitForTimeout(1500);
  await shot(m, 'phone-post'); await fits(m, 'a post, phone');
  for (const part of ['options', 'versions', 'review']) {
    const el = m.locator(`[data-part="${part}"]`);
    if (await el.count() && (await el.innerHTML()).trim()) { await el.scrollIntoViewIfNeeded(); await m.waitForTimeout(700); await shot(m, 'phone-post-' + part); }
  }

  check(!errors.length, 'no page errors ' + errors.join(' | '));
  check(!outside.length, 'nothing loaded from outside ' + [...new Set(outside)].join(' '));
  await browser.close();
  console.log(failed ? `${failed} failed` : 'all passed'); process.exit(failed ? 1 : 0);
})().catch(e => { console.log('FAIL ' + e.message); process.exit(1); });
