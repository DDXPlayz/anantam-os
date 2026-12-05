// Browser check of accounts and sign-in (ADR-0012), against tests/e2e/auth_preview.py.
// Usage: node tests/e2e/auth_flow.js <setup-link> <screenshot-dir>     (needs Playwright + Chromium)
// Uses Chrome's virtual authenticator for passkeys (a platform key with user verification, like Face ID or
// Touch ID) and Chrome's fake camera for the face flow.
const { chromium } = require('playwright');
const SETUP = process.argv[2];
const OUT = process.argv[3] || '/tmp/auth-shots';
const BASE = new URL(SETUP).origin;
const PW = 'violet harbour engine forty';
const fs = require('fs'); fs.mkdirSync(OUT, { recursive: true });
const log = (...a) => console.log('•', ...a);
function check(cond, msg) { if (!cond) { console.error('FAIL:', msg); process.exitCode = 1; } else log('ok', msg); }

(async () => {
  const browser = await chromium.launch({ args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'] });
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 860 }, permissions: ['camera'] });
  const page = await ctx.newPage();
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  const { authenticatorId } = await cdp.send('WebAuthn.addVirtualAuthenticator', { options: {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true } });

  // 1. The founder's one-time setup link: password, recovery codes, passkey, face.
  await page.goto(SETUP);
  await page.waitForSelector('#v-invite:not([hidden])');
  await page.screenshot({ path: `${OUT}/1-invite.png` });
  await page.fill('#n-password', PW); await page.fill('#n-password2', PW);
  await page.click('#f-invite button[type=submit]');
  await page.waitForSelector('#v-setup:not([hidden])');
  const codes = await page.$$eval('#codes span', s => s.map(x => x.textContent));
  check(codes.length === 10, 'ten recovery codes shown');
  await page.screenshot({ path: `${OUT}/2-recovery-codes.png` });
  await page.click('#b-add-passkey');
  await page.waitForFunction(() => /Passkey added/.test(document.getElementById('msg').textContent), null, { timeout: 15000 });
  const creds = await cdp.send('WebAuthn.getCredentials', { authenticatorId });
  check(creds.credentials.length === 1 && creds.credentials[0].isResidentCredential, 'passkey stored on the authenticator');
  await page.click('#b-add-face');
  await page.check('#c-consent');
  await page.click('#b-face-start');
  await page.waitForSelector('.aos-notch.open');
  await page.waitForTimeout(1300);
  await page.screenshot({ path: `${OUT}/3-face-enrol-notch.png` });
  await page.waitForFunction(() => /Face sign-in is ready/.test(document.getElementById('msg').textContent), null, { timeout: 20000 });
  await page.waitForTimeout(700);
  await page.screenshot({ path: `${OUT}/4-face-enrolled.png` });
  await page.waitForSelector('#v-setup:not([hidden])', { timeout: 5000 });
  await page.click('#b-continue');
  await page.waitForURL('**/api/v1/ui', { timeout: 15000 });
  await page.waitForTimeout(2500);
  check(await page.locator('#operator-name').textContent() !== '', 'command center loads for the new founder account');

  // 2. Team & Access: invite someone, change their access.
  await page.evaluate(() => document.querySelector('[data-nav="team"]').click());
  await page.waitForSelector('#inv-form', { timeout: 10000 });
  await page.fill('#inv-name', 'Meera Shah'); await page.fill('#inv-id', 'meera'); await page.selectOption('#inv-role', 'co_manager');
  await page.click('#inv-form button');
  await page.waitForSelector('#inv-out:not(.hidden) input', { timeout: 10000 });
  const invite = await page.inputValue('#inv-out input');
  check(invite.includes('/login?invite='), 'invite link created');
  await page.screenshot({ path: `${OUT}/5-team-invite.png` });
  await page.click('[data-access="meera"]');
  await page.waitForSelector('#acc-form');
  await page.check('#acc-form input[value="money.view"]');
  await page.click('#acc-form button:not([type=button])');
  await page.waitForTimeout(1200);
  await page.screenshot({ path: `${OUT}/6-team-after-access.png` });

  // 3. Account & security modal.
  await page.click('#btn-auth-open');
  await page.click('[data-auth-tab="passkey"]');
  await page.waitForSelector('#btn-pk-add');
  await page.screenshot({ path: `${OUT}/7-modal-passkeys.png` });
  await page.click('[data-auth-tab="sessions"]');
  await page.waitForSelector('#btn-signout');
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${OUT}/8-modal-sessions.png` });

  // 4. Sign out; this device is trusted, so face sign-in is offered. Then passkey sign-in.
  await page.click('#btn-signout');
  await page.waitForURL('**/login', { timeout: 10000 });
  await page.waitForSelector('#v-signin:not([hidden])');
  check(await page.isVisible('#b-face'), 'face sign-in offered on the trusted device');
  await page.screenshot({ path: `${OUT}/9-signin-trusted.png` });
  await page.click('#b-face');
  await page.waitForTimeout(1500);
  await page.screenshot({ path: `${OUT}/10-face-signin-notch.png` });
  await page.waitForURL('**/api/v1/ui', { timeout: 20000 });
  check(true, 'face sign-in on a trusted device reached the command center');
  const me = await page.evaluate(() => fetch('/api/v1/auth/me').then(r => r.json()));
  check(me.session.method === 'face' && !me.session.strong, 'face session is ordinary access, not strong');
  await page.evaluate(() => AOSAuth.api('POST', '/api/v1/auth/logout', {}));
  await page.goto(BASE + '/login');
  await page.click('#b-passkey');
  await page.waitForURL('**/api/v1/ui', { timeout: 15000 });
  const me2 = await page.evaluate(() => fetch('/api/v1/auth/me').then(r => r.json()));
  check(me2.session.method === 'passkey' && me2.session.strong, 'passkey sign-in is strong');

  // 5. A different browser: no face option; the invitee sets up their account.
  const ctx2 = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  const p2 = await ctx2.newPage();
  await p2.goto(BASE + '/login');
  await p2.waitForSelector('#v-signin:not([hidden])');
  check(!(await p2.isVisible('#b-face')), 'no face option on an untrusted device');
  await p2.screenshot({ path: `${OUT}/11-mobile-signin.png` });
  await p2.fill('#i-account', 'dhruva'); await p2.fill('#i-password', 'wrong password!!');
  await p2.click('#f-password button[type=submit]');
  await p2.waitForFunction(() => /don't match/.test(document.getElementById('msg').textContent));
  check(true, 'wrong password refused with a plain message');
  await p2.goto(invite);
  await p2.waitForSelector('#v-invite:not([hidden])');
  await p2.screenshot({ path: `${OUT}/12-mobile-invite.png` });

  check(errors.length === 0, 'no page errors' + (errors.length ? ': ' + errors.join(' | ') : ''));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
