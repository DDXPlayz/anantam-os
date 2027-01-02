'use strict';
// Arthur in the Windows tray and the Mac menu bar (ADR-0014, ADR-0030). Starts the Arthur server (local mode only, if not running) and the wake
// service, listens to the wake service's events, drops the notch from the top of the screen when Arthur is called,
// and keeps the command center one click away. Closing a window hides it; Quit is in the tray menu.
const { app, BrowserWindow, Tray, Menu, clipboard, dialog, nativeImage, globalShortcut, ipcMain, powerSaveBlocker, screen, shell,
  systemPreferences, Notification } = require('electron');
const { execFile, spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const path = require('path');
const https = require('https');
const os = require('os');
const L = require('./lib/logic');

if (!app.requestSingleInstanceLock()) { app.quit(); process.exit(0); }

// The app from the DMG carries the code, Python and the models (ADR-0031); otherwise the code is the repo folder's.
const BUNDLE = fs.existsSync(path.join(process.resourcesPath, 'arthur', 'app', 'run.py'))
  ? { root: process.resourcesPath, home: path.join(app.getPath('userData'), 'home') } : null;
if (BUNDLE) { fs.mkdirSync(BUNDLE.home, { recursive: true, mode: 0o700 }); fs.mkdirSync(path.join(BUNDLE.home, 'data'), { recursive: true }); }
const CONFIG_PATH = process.env.ARTHUR_DESKTOP_CONFIG || path.join(BUNDLE ? BUNDLE.home : __dirname, 'arthur-desktop.json');
const DOWNLOADS = 'https://github.com/ddxplayz/anantam-os/releases';
const TOKEN = crypto.randomBytes(24).toString('base64url');
const MAC = process.platform === 'darwin';
const LOGIN_AGENT = path.join(os.homedir(), 'Library', 'LaunchAgents', 'org.anantam.arthur.plist');
let cfg, tray, notch, center, connect, setup, started = false, status = null, quitting = false, awake = null;
const children = {};

function loadConfig() {
  if (!fs.existsSync(CONFIG_PATH)) fs.copyFileSync(path.join(__dirname, 'arthur-desktop.example.json'), CONFIG_PATH);
  if (BUNDLE) settleBundle();
  return L.mergeConfig(readConfig(), __dirname, process.env, BUNDLE);
}
// Python reads the settings file itself: the wake model's place is written there again whenever the app has moved.
function settleBundle() {
  const raw = readConfig(), wake = raw.wake = raw.wake || {};
  const models = path.join(BUNDLE.root, 'models');
  const model = fs.readdirSync(models).find(n => n.startsWith('vosk-model-'));
  const own = wake.vosk_model && !wake.vosk_model.includes('.app/Contents/Resources/') && fs.existsSync(wake.vosk_model);
  if (model && !own) wake.vosk_model = path.join(models, model);
  wake.score_log = wake.score_log || path.join(BUNDLE.home, 'data', 'wake-scores.jsonl');
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(raw, null, 2));
}
function envPath() { return path.join(cfg.workDir, '.env'); }
function needsSetup() { return Boolean(BUNDLE) && L.shouldStartServer(cfg) && !fs.existsSync(envPath()); }
function readConfig() { return JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8').replace(/^\uFEFF/, '')); }
function saveConfig(changes) {
  Object.assign(cfg, changes);
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(Object.assign(readConfig(), changes), null, 2));
}

// -- child processes ------------------------------------------------------------------
function reachable(url) {           // any answer means a server is there (an unhealthy one answers 503)
  return new Promise(res => {
    const req = (url.startsWith('https:') ? https : http).get(url + '/health', r => { r.resume(); res(true); });
    req.on('error', () => res(false));
    req.setTimeout(1500, () => { req.destroy(); res(false); });
  });
}

// Is it Arthur at that address, and not just any web server? Throws what to tell the person.
async function isArthur(url) {
  let r;
  try { r = await fetch(url + '/health', { signal: AbortSignal.timeout(15000), redirect: 'error' }); }
  catch (_) { throw new Error('Nothing answers there. Is that computer on, and is Tailscale connected on both?'); }
  const j = await r.json().catch(() => null);
  if (!j || typeof j.ok !== 'boolean') throw new Error('Something answers there, but it is not Arthur.');
}

function childEnvironment(extra = {}) {
  const env = Object.assign({}, process.env, BUNDLE ? L.bundleEnv(BUNDLE, CONFIG_PATH) : {}, extra);
  if (MAC) env.PATH = L.childPath(process.platform, process.env.PATH, os.homedir());
  return env;
}

// One of Arthur's own command line tools, run to its end. Gives what it said.
function runTool(args, timeout = 120000) {
  return new Promise(res => execFile(cfg.python, ['-m', ...args], { cwd: cfg.workDir, env: childEnvironment(), timeout, windowsHide: true, encoding: 'utf8' },
    (err, out, said) => res({ ok: !err, out: out.trim(), text: (err ? (said || out || err.message) : out).trim() })));
}

async function stopServer() {
  const child = children.server;
  if (!child) return;
  child.unwanted = true;
  const gone = new Promise(res => child.once('exit', res));
  child.kill();
  await Promise.race([gone, new Promise(res => setTimeout(res, 15000))]);
  if (child.exitCode === null && child.signalCode === null) { child.kill('SIGKILL'); await gone; }
}
async function startServer() {
  if (L.shouldStartServer(cfg) && !children.server && !(await reachable(cfg.aosUrl))) keepRunning('server', ['-m', 'app.run']);
}
async function answering(seconds = 90) {
  for (let i = 0; i < seconds; i++) { if (await reachable(cfg.aosUrl)) return true; await new Promise(r => setTimeout(r, 1000)); }
  return false;
}

function keepRunning(name, args, env = {}, attempt = 0) {
  const childEnv = childEnvironment(env);
  const child = spawn(cfg.python, args, { cwd: cfg.workDir, windowsHide: true, env: childEnv, stdio: ['pipe', 'pipe', 'pipe'] });   // stdin stays open: the wake service stops when we do
  const logFile = fs.createWriteStream(path.join(app.getPath('userData'), `${name}.log`), { flags: 'a' });
  child.stdout.pipe(logFile); child.stderr.pipe(logFile);
  children[name] = child;
  const began = Date.now();
  child.on('exit', code => {
    if (children[name] === child) delete children[name];
    if (quitting || child.unwanted) return;
    if (name === 'server' && code === L.MOVED) return notify('Arthur\'s data was moved to another computer. Use "Connect to an Arthur on another computer" in this menu.');
    const next = Date.now() - began > 60000 ? 0 : attempt + 1;
    if (next >= 6) return notify(`Arthur's ${name} keeps stopping (code ${code}). See ${name}.log in ${app.getPath('userData')}.`);
    setTimeout(() => { if (!children[name] && !(name === 'server' && !L.shouldStartServer(cfg))) keepRunning(name, args, env, next); }, L.backoff(next));
  });
  child.on('error', err => notify(`Could not start ${name}: ${err.message}. ${BUNDLE ? 'Install Arthur again from the disk image.' : 'Run the setup script again.'}`));
}

async function startServices() {
  // Only in local mode: with Arthur on the server (aosUrl or ARTHUR_SERVER_URL elsewhere) this PC runs no copy.
  started = true;
  await startServer();
  keepAwake();
  await allowMicrophone();
  keepRunning('wake', ['-m', 'app.desktop.service', '--config', CONFIG_PATH, '--exit-with-stdin'], { ARTHUR_WAKE_TOKEN: TOKEN });
  setTimeout(listen, 1500);
}

// macOS asks once, for Arthur by name; the wake service is our child, so our permission is the one it uses.
async function allowMicrophone() {
  if (!MAC || systemPreferences.getMediaAccessStatus('microphone') === 'granted') return;
  if (await systemPreferences.askForMediaAccess('microphone').catch(() => false)) return;
  notify('macOS blocks the microphone. Turn Arthur on under System Settings > Privacy & Security > Microphone, then start Arthur again.');
  shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone');
}

// The computer that runs Arthur for the others must not doze off (the screen still may).
function keepAwake() {
  const want = Boolean(cfg.keepAwake) && L.shouldStartServer(cfg);
  if (want && awake === null) awake = powerSaveBlocker.start('prevent-app-suspension');
  if (!want && awake !== null) { powerSaveBlocker.stop(awake); awake = null; }
}

// Show the Arthur at another address (or this computer's own again). The data stays where it is; nothing is copied.
async function switchHome(url) {
  if (url !== L.DEFAULTS.aosUrl || !cfg.startServer) await isArthur(url);     // our own is started below
  saveConfig({ aosUrl: url });
  if (!L.shouldStartServer(cfg)) await stopServer();
  if (needsSetup()) { refreshTray(); return openSetup(); }        // this computer's own Arthur was never set up
  if (started) await startServer(); else startServices();
  if (setup && !L.shouldStartServer(cfg)) setup.close();
  keepAwake(); refreshTray();
  if (notch) notch.loadURL(cfg.aosUrl + '/api/v1/desktop/notch').catch(() => {});
  if (center) { center.destroy(); center = null; }
  openCenter();
}

function openConnect() {
  if (connect) { connect.show(); connect.focus(); return; }
  connect = new BrowserWindow({ width: 520, height: 360, resizable: false, backgroundColor: '#000000', title: 'Connect to Arthur',
    autoHideMenuBar: true, webPreferences: { preload: path.join(__dirname, 'connect-preload.js'), contextIsolation: true, sandbox: true, nodeIntegration: false } });
  connect.on('closed', () => { connect = null; });
  connect.webContents.on('will-navigate', e => e.preventDefault());
  connect.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  connect.loadFile(path.join(__dirname, 'connect.html'));
  if (MAC) app.focus({ steal: true });
}
function fromConnect(e) { return connect && e.sender === connect.webContents; }
ipcMain.handle('connect:now', e => (fromConnect(e) ? { url: cfg.aosUrl, fixed: Boolean(process.env.ARTHUR_SERVER_URL) } : null));
ipcMain.handle('connect:to', async (e, typed) => {
  if (!fromConnect(e)) return null;
  try { await switchHome(typed === 'here' ? L.DEFAULTS.aosUrl : L.homeAddress(typed)); } catch (err) { return { error: err.message }; }
  if (connect) connect.close();
  return { ok: true };
});

// -- first-time setup, and settings afterwards (setup.html) -------------------------------------------------------
function openSetup() {
  if (setup) { setup.show(); setup.focus(); return; }
  setup = new BrowserWindow({ width: 620, height: 720, minWidth: 520, minHeight: 480, backgroundColor: '#000000', title: 'Arthur', autoHideMenuBar: true,
    webPreferences: { preload: path.join(__dirname, 'setup-preload.js'), contextIsolation: true, sandbox: true, nodeIntegration: false } });
  setup.on('closed', () => { setup = null; });
  setup.webContents.on('will-navigate', e => e.preventDefault());
  setup.webContents.setWindowOpenHandler(({ url }) => { if (url.startsWith('https://')) shell.openExternal(url); return { action: 'deny' }; });
  setup.loadFile(path.join(__dirname, 'setup.html'));
  if (MAC) { app.dock.show(); app.focus({ steal: true }); }
}

function readSecrets() { try { return fs.readFileSync(envPath(), 'utf8'); } catch (_) { return ''; } }
function saveSecrets(changes) {
  let text = readSecrets();
  if (!text) {
    text = fs.readFileSync(path.join(cfg.repoDir, '.env.example'), 'utf8');
    changes = Object.assign({ DASHBOARD_SECRET: crypto.randomBytes(32).toString('base64url') }, changes);
  }
  const tmp = envPath() + '.tmp';
  fs.writeFileSync(tmp, L.writeEnv(text, changes), { mode: 0o600 });
  fs.renameSync(tmp, envPath());
}

// The one-time link that sets the founder's password, opened in Arthur's own window.
async function openSignIn(account, name) {
  const r = await runTool(['app.identity.admin', 'founder', account, name]);
  const code = L.inviteCode(r.text);
  if (!r.ok || !code) throw new Error(r.text.split('\n').pop() || 'Could not make the sign-in link.');
  await startServer();
  if (!(await answering())) throw new Error('Arthur did not start. Open the logs folder from the menu and send server.log.');
  openCenter('/login?invite=' + encodeURIComponent(code));
}

// Move the data in or out with the server stopped; it starts again whatever happens.
async function withServerStopped(args) {
  await stopServer();
  const r = await runTool(args, 3600000);
  if (!r.ok) { await startServer(); throw new Error(r.text.split('\n').pop()); }
  return r.text;
}

const setupCalls = {
  state() {
    const env = L.readEnv(readSecrets());
    return { first: needsSetup(), local: L.shouldStartServer(cfg), fields: L.envState(env), name: cfg.name || '', account: cfg.account || '',
      moved: fs.existsSync(path.join(path.resolve(cfg.workDir, env.AOS_DB_PATH || 'data/aos.db'), '..', 'moved-away.txt')),
      claude: ['', '.exe', '.cmd'].some(x => childEnvironment().PATH.split(path.delimiter).some(d => d && fs.existsSync(path.join(d, 'claude' + x)))) };
  },
  accountFor: name => L.accountId(name),
  async begin({ name, account, keys }) {
    const who = String(name || '').trim().slice(0, 80);
    if (!who) throw new Error('Type your name first.');
    const id = L.checkedAccount(account || L.accountId(who));
    saveSecrets(Object.assign({ TEAM_ROLES: `${id}=founder` }, L.envChanges(keys)));
    saveConfig({ name: who, account: id });
    try { await openSignIn(id, who); } catch (err) { if (!started) startServices(); throw err; }
    if (!started) startServices();
    if (setup) setup.close();
  },
  async save({ keys }) {
    const changes = L.envChanges(keys);
    if (!Object.keys(changes).length) return { said: 'Nothing was changed.' };
    saveSecrets(changes);
    await stopServer(); await startServer();
    return { said: (await answering()) ? 'Saved. Arthur started again with it.' : 'Saved, but Arthur did not start again. Look in the logs folder (menu).' };
  },
  async signIn({ name, account }) {
    const who = String(name || '').trim().slice(0, 80);
    if (!who) throw new Error('Type your name first.');
    const id = L.checkedAccount(account);
    await openSignIn(id, who);
    saveConfig({ name: who, account: id });
    return { said: 'Choose a new password in the window that opened.' };
  },
  async bringIn() {
    const pick = await dialog.showOpenDialog(setup, { title: 'The file packed on the other computer', filters: [{ name: 'Packed Arthur', extensions: ['zip'] }], properties: ['openFile'] });
    if (pick.canceled) return { said: '' };
    if (!fs.existsSync(envPath())) saveSecrets({});
    const text = await withServerStopped(['tools.move_home', 'unpack', pick.filePaths[0]]);
    if (started) await startServer(); else startServices();
    if (await answering()) openCenter();
    return { said: text };
  },
  async packUp() {
    const pick = await dialog.showSaveDialog(setup, { title: 'Pack Arthur for another computer', defaultPath: path.join(app.getPath('desktop'), 'arthur-data.zip') });
    if (pick.canceled) return { said: '' };
    if (fs.existsSync(pick.filePath)) throw new Error('Choose a name that is not used yet.');
    await withServerStopped(['tools.move_home', 'pack', pick.filePath]);
    return { said: `Packed into ${pick.filePath}. Arthur has stopped on this computer; the data is still here.\nOn the new computer choose "Bring packed data in". Your keys are not in the file: type them in there again. Delete the file when the new computer works.` };
  },
  async stay() {
    const text = await withServerStopped(['tools.move_home', 'stay']);
    await startServer();
    return { said: text };
  },
  async check() {
    const r = await runTool(['tools.ready'], 300000);
    return { said: [L.wakeLine(status), r.out || r.text].filter(Boolean).join('\n') };
  },
  async addDesigns() {
    const pick = await dialog.showOpenDialog(setup, { title: 'The design pack (a zip)', filters: [{ name: 'Design pack', extensions: ['zip'] }], properties: ['openFile'] });
    if (pick.canceled) return { said: '' };
    const r = await runTool(['tools.social_pipeline', 'install', pick.filePaths[0]], 600000);
    if (!/^Installed version /m.test(r.out)) throw new Error(r.text.split('\n').pop() || 'The design pack was not added.');
    await stopServer(); await startServer();
    return { said: `${r.out}\n${(await answering()) ? 'Arthur started again with it.' : 'Arthur did not start again. Look in the logs folder (menu).'}` };
  },
  file() { if (!readSecrets()) throw new Error('Set Arthur up first.'); if (MAC) spawn('/usr/bin/open', ['-t', envPath()]); else shell.openPath(envPath()); return { said: 'After you save the file, choose "Restart Arthur" here.' }; },
  async restart() { await stopServer(); await startServer(); return { said: (await answering()) ? 'Arthur started again.' : 'Arthur did not start. Look in the logs folder (menu).' }; },
  connect() { openConnect(); return {}; },
};
let setupBusy = false;
ipcMain.handle('setup:call', async (e, what, data) => {
  if (!setup || e.sender !== setup.webContents || !Object.hasOwn(setupCalls, what)) return null;
  const quick = ['state', 'accountFor', 'connect', 'file'].includes(what);
  if (!quick && setupBusy) return { error: 'One moment, the last step is still running.' };
  if (!quick) setupBusy = true;
  try { return (await setupCalls[what](data || {})) ?? {}; } catch (err) { return { error: err.message }; } finally { if (!quick) setupBusy = false; }
});

// Sharing from the menu: the same tool as `python -m tools.share_home`.
async function share(stop = false) {
  const r = await runTool(['tools.share_home', ...(stop ? ['stop'] : [])], 180000);
  const link = r.ok ? '' : L.tailscaleLink(r.text);
  const pick = await dialog.showMessageBox({ type: r.ok ? 'info' : 'warning', title: 'Arthur', message: r.ok ? (stop ? 'Not shared any more' : 'Arthur is shared with your own devices') : 'Not shared yet',
    detail: r.text.replace('then run this again', 'then choose this menu item again'), buttons: link ? ['Open the page', 'Close'] : ['OK'] });
  if (link && pick.response === 0) shell.openExternal(link);
}

// -- the wake service's local API ------------------------------------------------------
function wakeCall(method, p, body) {
  return new Promise((res, rej) => {
    const data = body ? Buffer.from(JSON.stringify(body)) : null;
    const req = http.request({ host: '127.0.0.1', port: cfg.wake.port, path: p, method,
      headers: Object.assign({ 'X-Arthur-Token': TOKEN }, data ? { 'Content-Type': 'application/json', 'Content-Length': data.length } : {}) },
    r => { const parts = []; r.on('data', c => parts.push(c)); r.on('end', () => res({ status: r.statusCode, body: Buffer.concat(parts) })); });
    req.on('error', rej);
    req.setTimeout(5000, () => req.destroy(new Error('timeout')));
    if (data) req.write(data);
    req.end();
  });
}

let sseAttempt = 0;
function listen() {
  const parser = new L.SSEParser(onEvent);
  const req = http.get({ host: '127.0.0.1', port: cfg.wake.port, path: '/events', headers: { 'X-Arthur-Token': TOKEN } }, r => {
    if (r.statusCode !== 200) { r.resume(); return retry(); }
    sseAttempt = 0;
    r.on('data', c => parser.push(c));
    r.on('end', retry);
  });
  req.on('error', retry);
  function retry() { if (!quitting) setTimeout(listen, L.backoff(sseAttempt++)); }
}

function onEvent(ev) {
  if (ev.type === 'hello') {
    status = ev;
    if (ev.notice) setTimeout(() => onEvent({ type: 'error', message: ev.notice, state: ev.state }), 2500);  // after the notch loads
  }
  else if (status) { status.state = ev.state; if (ev.type === 'mic') status.mic = ev.on; }
  refreshTray();
  if (['wake', 'maybe', 'utterance', 'timeout', 'error', 'mic', 'level'].includes(ev.type)) {
    if (['wake', 'maybe', 'error', 'mic'].includes(ev.type)) showNotch();
    if (notch) notch.webContents.send('arthur:event', ev);
  }
}

// -- windows --------------------------------------------------------------------------
function makeNotch() {
  notch = new BrowserWindow({ width: 440, height: 230, frame: false, transparent: true, resizable: false, movable: false,
    alwaysOnTop: true, skipTaskbar: true, show: false, hasShadow: false, focusable: true, backgroundColor: '#00000000',
    ...(MAC ? { type: 'panel' } : {}),               // over full-screen apps on a Mac, without taking the keyboard
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: true, nodeIntegration: false } });
  notch.setAlwaysOnTop(true, 'screen-saver');
  notch.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
  // The server may still be starting: keep trying until the page loads.
  notch.webContents.on('did-fail-load', (_e, code, _d, _u, isMain) => isMain && code !== -3 && setTimeout(() => notch && notch.loadURL(cfg.aosUrl + '/api/v1/desktop/notch'), 3000));
  notch.loadURL(cfg.aosUrl + '/api/v1/desktop/notch').catch(() => {});
  notch.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: 'deny' }; });
}

function showNotch() {
  if (!notch) return;
  const display = screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  notch.setBounds(L.notchBounds(display.workArea));
  if (!notch.isVisible()) notch.showInactive();        // never steal focus from what the founder is typing in
}

function openCenter(p = '') {
  if (needsSetup()) return openSetup();
  const url = cfg.aosUrl + (p && p.startsWith('/') ? p : '/api/v1/ui');
  if (!center) {
    center = new BrowserWindow({ width: 1440, height: 900, backgroundColor: '#000000', title: 'A.R.T.H.U.R.', autoHideMenuBar: true,
      icon: path.join(__dirname, 'assets', 'icon.png'),
      webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false } });
    center.on('close', e => { if (!quitting) { e.preventDefault(); center.hide(); if (MAC) app.dock.hide(); } });
    center.webContents.on('did-fail-load', (_e, code, _d, failed, isMain) => { if (isMain && code !== -3) waitForHome(center, failed); });
    center.webContents.setWindowOpenHandler(({ url: u }) => {
      if (L.sameOrigin(u, cfg.aosUrl)) return { action: 'allow' };
      shell.openExternal(u); return { action: 'deny' };
    });
    center.loadURL(url).catch(() => {});
  } else if (p) center.loadURL(url).catch(() => {});
  if (MAC) app.dock.show();
  center.show(); center.focus();
  if (MAC) app.focus({ steal: true });
}

// Arthur's computer is off or unreachable: say so, and open the page by itself once it answers.
function waitForHome(win, url) {
  if (!L.sameOrigin(url, cfg.aosUrl)) return;
  const home = cfg.aosUrl;
  win.loadFile(path.join(__dirname, 'offline.html'), { query: { at: L.isLocalUrl(home) ? '' : new URL(home).host } }).catch(() => {});
  const again = setInterval(async () => {
    if (win.isDestroyed() || cfg.aosUrl !== home) return clearInterval(again);
    if (await reachable(home) && !win.isDestroyed()) { clearInterval(again); win.loadURL(url).catch(() => {}); }
  }, 4000);
}

// Microphone, camera (face sign-in) and passkeys only for the Arthur server's own pages.
function guardPermissions(session) {
  session.setPermissionRequestHandler(async (wc, perm, cb, details) => {
    const ok = L.sameOrigin(details.requestingUrl || wc.getURL(), cfg.aosUrl) && ['media', 'notifications', 'clipboard-sanitized-write'].includes(perm);
    if (ok && MAC && perm === 'media') {             // face sign-in and talking in the page need macOS's yes as well
      for (const t of details.mediaTypes || []) {
        if (!(await systemPreferences.askForMediaAccess(t === 'video' ? 'camera' : 'microphone').catch(() => false))) return cb(false);
      }
    }
    cb(ok);
  });
}

// -- tray -------------------------------------------------------------------------------
function icon(kind) {
  const img = nativeImage.createFromPath(path.join(__dirname, 'assets', `tray-${kind}.png`));
  return MAC ? img.resize({ width: 18, height: 18 }) : img;            // the menu bar is 22 points high
}

function refreshTray() {
  if (!tray) return;
  const t = L.trayState(status);
  tray.setImage(icon(t.icon));
  tray.setToolTip(t.tip);
  const micOn = !!(status && status.mic);
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Open command center', click: () => openCenter() },
    { label: `Talk now (${L.hotkeyLabel(cfg.hotkey, process.platform)})`, enabled: micOn, click: talkNow },
    { type: 'separator' },
    { label: micOn ? 'Microphone ON: click to turn OFF' : 'Microphone OFF: click to turn ON', click: () => setMic(!micOn) },
    { label: L.isLocalUrl(cfg.aosUrl) ? 'Arthur runs on this computer' : `Arthur runs at ${new URL(cfg.aosUrl).host}`, enabled: false },
    ...(cfg.shareUrl && L.isLocalUrl(cfg.aosUrl) ? [{ label: 'Copy the address for my other devices', click: copyShare }] : []),
    ...(L.shouldStartServer(cfg) ? [cfg.shareUrl ? { label: 'Stop sharing with my other devices', click: () => share(true) }
      : { label: 'Share with my phone and other computers\u2026', click: () => share() }] : []),
    { label: 'Connect to an Arthur on another computer\u2026', click: openConnect },
    ...(L.shouldStartServer(cfg) ? [{ label: 'Settings and keys\u2026', click: openSetup }] : []),
    { type: 'separator' },
    { label: MAC ? 'Start Arthur when I sign in' : 'Start Arthur when Windows starts', type: 'checkbox', checked: !!cfg.startOnLogin, click: m => setLogin(m.checked) },
    { type: 'separator' },
    ...(BUNDLE ? [{ label: 'Get the newest Arthur\u2026', click: () => shell.openExternal(DOWNLOADS) }] : []),
    { label: 'Open logs folder', click: () => shell.openPath(app.getPath('userData')) },
    { label: 'Quit Arthur', click: () => { quitting = true; app.quit(); } },
  ]));
}

function copyShare() {
  clipboard.writeText(cfg.shareUrl);
  notify(`Copied. On your phone open ${cfg.shareUrl}/mobile; on another computer, paste it under "Connect to an Arthur on another computer".`);
}
function setMic(on) { wakeCall('POST', '/mic', { on }).catch(() => notify('The wake service is not running yet.')); }
function talkNow() {
  wakeCall('POST', '/listen', {}).then(r => { if (r.status === 409) notify('The microphone is off. Turn it on from the tray first.'); })
    .catch(() => notify('The wake service is not running yet.'));
}

function setLogin(on) {
  if (MAC) {
    const bundle = L.appBundle(process.execPath);
    if (on && bundle && !L.isTemporaryPlace(process.execPath)) { fs.mkdirSync(path.dirname(LOGIN_AGENT), { recursive: true }); fs.writeFileSync(LOGIN_AGENT, L.launchAgent(bundle)); }
    else if (!on) fs.rmSync(LOGIN_AGENT, { force: true });
  } else {
    app.setLoginItemSettings({ openAtLogin: on, path: process.execPath, args: app.isPackaged ? [] : [app.getAppPath()] });
  }
  saveConfig({ startOnLogin: on });
}

function notify(body) {
  if (Notification.isSupported()) new Notification({ title: 'Arthur', body, silent: true }).show();
}

// -- the notch page's bridge (only for the app's own page) ---------------------------------------
function fromApp(e) { return notch && e.sender === notch.webContents && L.sameOrigin(e.senderFrame.url, cfg.aosUrl); }

ipcMain.handle('arthur:utterance', async (e, id) => {
  if (!fromApp(e) || !/^[a-f0-9]{6,32}$/.test(id)) return null;
  const r = await wakeCall('GET', '/utterance/' + id).catch(() => null);
  return r && r.status === 200 ? new Uint8Array(r.body) : null;
});
ipcMain.on('arthur:mic', (e, on) => fromApp(e) && setMic(on));
ipcMain.on('arthur:confirm', (e, answer) => fromApp(e) && wakeCall('POST', '/confirm', { answer }).catch(() => {}));
ipcMain.on('arthur:speaking', (e, on) => fromApp(e) && wakeCall('POST', '/speaking', { on }).catch(() => {}));
ipcMain.on('arthur:center', (e, p) => fromApp(e) && openCenter(p));
ipcMain.on('arthur:hide', e => fromApp(e) && notch.hide());

// -- start --------------------------------------------------------------------------------
app.on('second-instance', () => cfg && openCenter());
app.on('activate', () => cfg && tray && openCenter());     // the app opened again from Finder, Launchpad or the Dock
app.on('window-all-closed', () => {});   // stay in the tray
app.on('before-quit', () => {
  quitting = true;
  globalShortcut.unregisterAll();
  for (const c of Object.values(children)) { try { c.kill(); } catch (_) { /* already gone */ } }
});

// Opened straight from the disk image: offer to install. True when the app is about to start again from Applications.
async function movedToApplications() {
  if (!BUNDLE || !MAC || !L.isTemporaryPlace(process.execPath)) return false;
  app.focus({ steal: true });
  const pick = await dialog.showMessageBox({ message: 'Put Arthur in your Applications folder?', detail: 'He needs to stay in one place to start by himself and keep the microphone permission.',
    buttons: ['Move to Applications', 'Quit'], defaultId: 0, cancelId: 1 });
  if (pick.response === 0) {
    try { if (app.moveToApplicationsFolder()) return true; } catch (_) { /* said below */ }
    await dialog.showMessageBox({ message: 'macOS did not allow that.', detail: 'Drag Arthur onto the Applications folder in the disk image window, then open it from Applications.' });
  }
  app.quit();
  return true;
}

app.whenReady().then(async () => {
  app.setAppUserModelId('org.anantam.arthur');
  if (await movedToApplications()) return;
  try { cfg = loadConfig(); } catch (err) { notify(`Arthur's settings file is broken: ${err.message}`); app.quit(); return; }
  if (cfg.startOnLogin) setLogin(true);
  guardPermissions(require('electron').session.defaultSession);
  tray = new Tray(icon('off'));
  if (MAC) {
    app.dock.hide();
    // Without an application menu, Cmd+C, Cmd+V and Cmd+W do nothing in the windows.
    Menu.setApplicationMenu(Menu.buildFromTemplate([{ role: 'appMenu' }, { role: 'editMenu' }, { role: 'viewMenu' }, { role: 'windowMenu' }]));
  } else tray.on('click', () => openCenter());           // on a Mac a click opens the menu
  refreshTray();
  globalShortcut.register(cfg.hotkey, talkNow);
  globalShortcut.register(cfg.micHotkey, () => setMic(!(status && status.mic)));
  // tools/share_home.py writes the address while we run: pick it up without a restart.
  fs.watchFile(CONFIG_PATH, { interval: 5000 }, () => {
    try { const raw = readConfig(); cfg.shareUrl = raw.shareUrl || ''; cfg.keepAwake = Boolean(raw.keepAwake); keepAwake(); refreshTray(); } catch (_) { /* half written: the next change is read */ }
  });
  makeNotch();
  if (needsSetup()) return openSetup();
  if (MAC && !process.argv.includes('--background')) openCenter();     // opened by hand, not at sign-in: show something
  await startServices();
});
