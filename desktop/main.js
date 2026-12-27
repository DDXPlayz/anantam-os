'use strict';
// Arthur in the Windows tray and the Mac menu bar (ADR-0014, ADR-0030). Starts the Arthur server (local mode only, if not running) and the wake
// service, listens to the wake service's events, drops the notch from the top of the screen when Arthur is called,
// and keeps the command center one click away. Closing a window hides it; Quit is in the tray menu.
const { app, BrowserWindow, Tray, Menu, clipboard, nativeImage, globalShortcut, ipcMain, powerSaveBlocker, screen, shell,
  systemPreferences, Notification } = require('electron');
const { spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const path = require('path');
const https = require('https');
const os = require('os');
const L = require('./lib/logic');

if (!app.requestSingleInstanceLock()) { app.quit(); process.exit(0); }

const CONFIG_PATH = process.env.ARTHUR_DESKTOP_CONFIG || path.join(__dirname, 'arthur-desktop.json');
const TOKEN = crypto.randomBytes(24).toString('base64url');
const MAC = process.platform === 'darwin';
const LOGIN_AGENT = path.join(os.homedir(), 'Library', 'LaunchAgents', 'org.anantam.arthur.plist');
let cfg, tray, notch, center, connect, status = null, quitting = false, awake = null;
const children = {};

function loadConfig() {
  if (!fs.existsSync(CONFIG_PATH)) fs.copyFileSync(path.join(__dirname, 'arthur-desktop.example.json'), CONFIG_PATH);
  return L.mergeConfig(readConfig(), __dirname);
}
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

function keepRunning(name, args, env = {}, attempt = 0) {
  const childEnv = Object.assign({}, process.env, env);
  if (MAC) childEnv.PATH = L.childPath(process.platform, process.env.PATH, os.homedir());
  const child = spawn(cfg.python, args, { cwd: cfg.repoDir, windowsHide: true, env: childEnv, stdio: ['pipe', 'pipe', 'pipe'] });   // stdin stays open: the wake service stops when we do
  const logFile = fs.createWriteStream(path.join(app.getPath('userData'), `${name}.log`), { flags: 'a' });
  child.stdout.pipe(logFile); child.stderr.pipe(logFile);
  children[name] = child;
  const started = Date.now();
  child.on('exit', code => {
    if (children[name] === child) delete children[name];
    if (quitting || child.unwanted) return;
    if (name === 'server' && code === L.MOVED) return notify('Arthur\'s data was moved to another computer. Use "Connect to an Arthur on another computer" in this menu.');
    const next = Date.now() - started > 60000 ? 0 : attempt + 1;
    if (next >= 6) return notify(`Arthur's ${name} keeps stopping (code ${code}). See ${name}.log in ${app.getPath('userData')}.`);
    setTimeout(() => keepRunning(name, args, env, next), L.backoff(next));
  });
  child.on('error', err => notify(`Could not start ${name}: ${err.message}. Run the setup script again.`));
}

async function startServices() {
  // Only in local mode: with Arthur on the server (aosUrl or ARTHUR_SERVER_URL elsewhere) this PC runs no copy.
  if (L.shouldStartServer(cfg) && !(await reachable(cfg.aosUrl))) keepRunning('server', ['-m', 'app.run']);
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
  if (!L.shouldStartServer(cfg) && children.server) { children.server.unwanted = true; children.server.kill(); }
  if (L.shouldStartServer(cfg) && !children.server && !(await reachable(cfg.aosUrl))) keepRunning('server', ['-m', 'app.run']);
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
    { label: 'Connect to an Arthur on another computer\u2026', click: openConnect },
    { type: 'separator' },
    { label: MAC ? 'Start Arthur when I sign in' : 'Start Arthur when Windows starts', type: 'checkbox', checked: !!cfg.startOnLogin, click: m => setLogin(m.checked) },
    { type: 'separator' },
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
    if (on && bundle) { fs.mkdirSync(path.dirname(LOGIN_AGENT), { recursive: true }); fs.writeFileSync(LOGIN_AGENT, L.launchAgent(bundle)); }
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

app.whenReady().then(async () => {
  app.setAppUserModelId('org.anantam.arthur');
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
  await startServices();
});
