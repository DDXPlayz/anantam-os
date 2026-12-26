'use strict';
// Arthur in the Windows tray (ADR-0014). Starts the Arthur server (local mode only, if not running) and the wake
// service, listens to the wake service's events, drops the notch from the top of the screen when Arthur is called,
// and keeps the command center one click away. Closing a window hides it; Quit is in the tray menu.
const { app, BrowserWindow, Tray, Menu, nativeImage, globalShortcut, ipcMain, screen, shell, Notification } = require('electron');
const { spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const path = require('path');
const L = require('./lib/logic');

if (!app.requestSingleInstanceLock()) { app.quit(); process.exit(0); }

const CONFIG_PATH = process.env.ARTHUR_DESKTOP_CONFIG || path.join(__dirname, 'arthur-desktop.json');
const TOKEN = crypto.randomBytes(24).toString('base64url');
let cfg, tray, notch, center, status = null, quitting = false;
const children = {};

function loadConfig() {
  if (!fs.existsSync(CONFIG_PATH)) fs.copyFileSync(path.join(__dirname, 'arthur-desktop.example.json'), CONFIG_PATH);
  return L.mergeConfig(JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8').replace(/^\uFEFF/, '')), __dirname);
}

// -- child processes ------------------------------------------------------------------
function reachable(url) {           // any answer means a server is there (an unhealthy one answers 503)
  return new Promise(res => {
    const req = http.get(url + '/health', r => { r.resume(); res(true); });
    req.on('error', () => res(false));
    req.setTimeout(1500, () => { req.destroy(); res(false); });
  });
}

function keepRunning(name, args, env = {}, attempt = 0) {
  const child = spawn(cfg.python, args, { cwd: cfg.repoDir, windowsHide: true,
    env: Object.assign({}, process.env, env), stdio: ['pipe', 'pipe', 'pipe'] });   // stdin stays open: the wake service stops when we do
  const logFile = fs.createWriteStream(path.join(app.getPath('userData'), `${name}.log`), { flags: 'a' });
  child.stdout.pipe(logFile); child.stderr.pipe(logFile);
  children[name] = child;
  const started = Date.now();
  child.on('exit', code => {
    delete children[name];
    if (quitting) return;
    const next = Date.now() - started > 60000 ? 0 : attempt + 1;
    if (next >= 6) return notify(`Arthur's ${name} keeps stopping (code ${code}). See ${name}.log in ${app.getPath('userData')}.`);
    setTimeout(() => keepRunning(name, args, env, next), L.backoff(next));
  });
  child.on('error', err => notify(`Could not start ${name}: ${err.message}. Run the setup script again.`));
}

async function startServices() {
  // Only in local mode: with Arthur on the server (aosUrl or ARTHUR_SERVER_URL elsewhere) this PC runs no copy.
  if (L.shouldStartServer(cfg) && !(await reachable(cfg.aosUrl))) keepRunning('server', ['-m', 'app.run']);
  keepRunning('wake', ['-m', 'app.desktop.service', '--config', CONFIG_PATH, '--exit-with-stdin'], { ARTHUR_WAKE_TOKEN: TOKEN });
  setTimeout(listen, 1500);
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
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: true, nodeIntegration: false } });
  notch.setAlwaysOnTop(true, 'screen-saver');
  notch.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  // The server may still be starting: keep trying until the page loads.
  notch.webContents.on('did-fail-load', () => setTimeout(() => notch && notch.loadURL(cfg.aosUrl + '/api/v1/desktop/notch'), 3000));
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
    center.on('close', e => { if (!quitting) { e.preventDefault(); center.hide(); } });
    center.webContents.setWindowOpenHandler(({ url: u }) => {
      if (L.sameOrigin(u, cfg.aosUrl)) return { action: 'allow' };
      shell.openExternal(u); return { action: 'deny' };
    });
    center.loadURL(url);
  } else if (p) center.loadURL(url);
  center.show(); center.focus();
}

// Microphone, camera (face sign-in) and passkeys only for the Arthur server's own pages.
function guardPermissions(session) {
  session.setPermissionRequestHandler((wc, perm, cb, details) =>
    cb(L.sameOrigin(details.requestingUrl || wc.getURL(), cfg.aosUrl) && ['media', 'notifications', 'clipboard-sanitized-write'].includes(perm)));
}

// -- tray -------------------------------------------------------------------------------
function icon(kind) {
  return nativeImage.createFromPath(path.join(__dirname, 'assets', `tray-${kind}.png`));
}

function refreshTray() {
  if (!tray) return;
  const t = L.trayState(status);
  tray.setImage(icon(t.icon));
  tray.setToolTip(t.tip);
  const micOn = !!(status && status.mic);
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Open command center', click: () => openCenter() },
    { label: `Talk now (${cfg.hotkey.replace('Control', 'Ctrl')})`, enabled: micOn, click: talkNow },
    { type: 'separator' },
    { label: micOn ? 'Microphone ON: click to turn OFF' : 'Microphone OFF: click to turn ON', click: () => setMic(!micOn) },
    { label: 'Start Arthur when Windows starts', type: 'checkbox', checked: !!cfg.startOnLogin, click: m => setLogin(m.checked) },
    { type: 'separator' },
    { label: 'Open logs folder', click: () => shell.openPath(app.getPath('userData')) },
    { label: 'Quit Arthur', click: () => { quitting = true; app.quit(); } },
  ]));
}

function setMic(on) { wakeCall('POST', '/mic', { on }).catch(() => notify('The wake service is not running yet.')); }
function talkNow() {
  wakeCall('POST', '/listen', {}).then(r => { if (r.status === 409) notify('The microphone is off. Turn it on from the tray first.'); })
    .catch(() => notify('The wake service is not running yet.'));
}

function setLogin(on) {
  cfg.startOnLogin = on;
  app.setLoginItemSettings({ openAtLogin: on, path: process.execPath, args: app.isPackaged ? [] : [app.getAppPath()] });
  const raw = JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8').replace(/^\uFEFF/, '')); raw.startOnLogin = on;
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(raw, null, 2));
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
app.on('second-instance', () => openCenter());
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
  tray.on('click', () => openCenter());
  refreshTray();
  globalShortcut.register(cfg.hotkey, talkNow);
  globalShortcut.register(cfg.micHotkey, () => setMic(!(status && status.mic)));
  await startServices();
  makeNotch();
});
