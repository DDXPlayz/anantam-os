// The app from the DMG, from nothing to signed in, the way a person does it (ADR-0031). Needs playwright.
//   node tests/e2e/first_run.js /Applications/Arthur.app/Contents/MacOS/Electron [folder for screenshots]
// Run it where Arthur was never set up: it makes a founder called Asha and leaves her there. No real keys are used.
const { _electron } = require('playwright');
const fs = require('fs');
const path = require('path');

const [exe, shots = '/tmp/first-run'] = process.argv.slice(2);
const PASSWORD = 'correct horse battery staple 42';
let failed = 0;
const check = (name, ok, more = '') => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${name} ${ok ? '' : more}`); if (!ok) failed++; };
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function windowAt(app, part, seconds = 60) {
  for (let i = 0; i < seconds * 2; i++) {
    for (const w of app.windows()) if (!w.isClosed() && w.url().includes(part)) return w;
    await sleep(500);
  }
  throw new Error(`no window at ${part}; have ${app.windows().map(w => w.url())}`);
}

(async () => {
  fs.mkdirSync(shots, { recursive: true });
  const launch = () => _electron.launch({ executablePath: exe, args: process.platform === 'linux' ? ['--no-sandbox'] : [], timeout: 90000 });
  let app = await launch();
  const home = path.join(await app.evaluate(({ app: a }) => a.getPath('userData')), 'home');
  const setup = await windowAt(app, 'setup.html');
  await setup.waitForFunction(() => document.getElementById('title').textContent === 'Set up Arthur');
  check('nothing runs before setup', !(await fetch('http://127.0.0.1:8000/health').catch(() => null)));
  check('no secret file before setup', !fs.existsSync(path.join(home, '.env')));
  await setup.click('#begin');
  await setup.waitForFunction(() => document.getElementById('said').className === 'bad');
  check('asks for a name', /name/.test(await setup.textContent('#said')));
  await setup.fill('#name', 'Asha Example');
  await setup.waitForFunction(() => document.getElementById('account').value === 'asha');
  await setup.fill('#GROQ_API_KEY', 'gsk_made_up_for_this_test');
  await setup.screenshot({ path: path.join(shots, '1-setup.png') });
  await setup.click('#begin');

  let center = await windowAt(app, '/login?invite=', 120);
  await center.waitForSelector('#n-password', { state: 'visible', timeout: 60000 });
  check('setup window closes', setup.isClosed() || !app.windows().includes(setup));
  const env = fs.readFileSync(path.join(home, '.env'), 'utf8');
  check('key and founder saved', env.includes('GROQ_API_KEY=gsk_made_up_for_this_test') && env.includes('TEAM_ROLES=asha=founder'));
  check('a fresh sign-in secret', /^DASHBOARD_SECRET=.{40,}$/m.test(env));
  check('only this user can read it', (fs.statSync(path.join(home, '.env')).mode & 0o77) === 0);
  await center.fill('#n-password', PASSWORD);
  const again = center.locator('#f-invite input[type=password]');
  if (await again.count() > 1) await again.nth(1).fill(PASSWORD);
  await center.screenshot({ path: path.join(shots, '2-password.png') });
  await center.locator('#f-invite button[type=submit]').click();
  await sleep(5000);
  await center.screenshot({ path: path.join(shots, '3-after-password.png') });
  await center.goto('http://127.0.0.1:8000/api/v1/ui');
  await sleep(4000);
  const state = await center.evaluate(() => fetch('/api/v1/dashboard').then(r => r.status).catch(e => String(e)));
  check('signed in', !center.url().includes('/login'), `${center.url()} ${state}`);
  await center.screenshot({ path: path.join(shots, '4-command-center.png') });
  check('data is in the app\'s own folder', fs.existsSync(path.join(home, 'data', 'aos.db')) && fs.existsSync(path.join(home, 'data', 'identity.sqlite')));

  await app.evaluate(({ app: a }) => { setTimeout(() => a.quit(), 100); });
  await sleep(8000);
  check('quitting stops the server', !(await fetch('http://127.0.0.1:8000/health').catch(() => null)));

  app = await launch();                         // the second start: straight to Arthur, still signed in
  let ok = false;
  for (let i = 0; i < 90 && !ok; i++) { ok = Boolean(await fetch('http://127.0.0.1:8000/health').catch(() => null)); await sleep(1000); }
  check('the second start needs no setup', ok && !app.windows().some(w => w.url().includes('setup.html')));
  if (process.platform === 'darwin') {
    center = await windowAt(app, '/api/v1/ui');
    await sleep(4000);
    check('opens the command center, still signed in', !center.url().includes('/login'), center.url());
  }
  await app.evaluate(({ app: a }) => { setTimeout(() => a.quit(), 100); });
  await sleep(6000);
  console.log(failed ? `${failed} FAILED` : 'ALL PASSED');
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
