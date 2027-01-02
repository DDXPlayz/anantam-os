'use strict';
// The parts of the tray app that are plain logic, kept apart from Electron so `node --test` can check them.
const path = require('path');

const DEFAULTS = {
  aosUrl: 'http://127.0.0.1:8000', repoDir: '..', python: '', startServer: true, startOnLogin: true,
  shareUrl: '', keepAwake: false,        // set by `python -m tools.share_home` on the computer that runs Arthur
  hotkey: 'Control+Alt+A', micHotkey: 'Control+Alt+M',
  wake: { phrase: 'arthur', port: 8765, mic_on: true, act_at: 0.8, confirm_at: 0.55 },
};

// ARTHUR_SERVER_URL (environment) wins over aosUrl in the settings file: point it at the Oracle server and this PC
// only shows Arthur, it never runs a second copy (two copies would both poll Telegram and send every brief twice).
// bundle: { root, home } for the app from the DMG (ADR-0031): it carries its own code and Python and keeps data in home.
function mergeConfig(raw, appDir, env = process.env, bundle = null) {
  const cfg = Object.assign({}, DEFAULTS, raw || {});
  cfg.wake = Object.assign({}, DEFAULTS.wake, (raw && raw.wake) || {});
  if (env && env.ARTHUR_SERVER_URL) cfg.aosUrl = env.ARTHUR_SERVER_URL;
  cfg.aosUrl = String(cfg.aosUrl).replace(/\/+$/, '');
  const u = new URL(cfg.aosUrl);                       // throws on a bad address: better at start than later
  if (!['http:', 'https:'].includes(u.protocol)) throw new Error('aosUrl must be http or https');
  if (bundle) {                                        // never from the settings: the app may be moved or replaced
    cfg.repoDir = path.join(bundle.root, 'arthur');
    cfg.python = path.join(bundle.root, 'python', 'bin', 'python3');
    cfg.workDir = bundle.home;
    return cfg;
  }
  cfg.repoDir = path.resolve(appDir, cfg.repoDir);
  cfg.workDir = cfg.repoDir;
  if (!cfg.python) cfg.python = pythonIn(cfg.repoDir, process.platform);
  return cfg;
}

// Local mode only: a server is started on this PC when the settings ask for it AND Arthur's address is this PC.
function isLocalUrl(url) {
  try { return ['127.0.0.1', 'localhost', '[::1]'].includes(new URL(url).hostname); } catch (_) { return false; }
}

function shouldStartServer(cfg) { return Boolean(cfg.startServer) && isLocalUrl(cfg.aosUrl); }

function pythonIn(repoDir, platform) {
  return platform === 'win32' ? path.join(repoDir, '.venv', 'Scripts', 'python.exe')
                              : path.join(repoDir, '.venv', 'bin', 'python');
}

// The address of the Arthur this computer should show, as a person types or pastes it. https, or this computer:
// a sign-in and a microphone recording must not cross a network in the clear (and browsers refuse the mic there).
function homeAddress(typed) {
  let t = String(typed || '').trim();
  if (!t) throw new Error('Paste the address first.');
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(t)) t = (isLocalUrl('http://' + t) ? 'http://' : 'https://') + t;
  let u;
  try { u = new URL(t); } catch (_) { throw new Error('That is not a web address.'); }
  if (u.username || u.password) throw new Error('Leave the name and password out of the address.');
  if (u.protocol !== 'https:' && !(u.protocol === 'http:' && isLocalUrl(u.origin))) throw new Error('The address must start with https://.');
  return u.origin;
}

// macOS: the hotkeys as people there know them.
function hotkeyLabel(hotkey, platform) {
  return platform === 'darwin' ? hotkey.replace('CommandOrControl', 'Cmd').replace('Command', 'Cmd').replace('Alt', 'Option')
                               : hotkey.replace('CommandOrControl', 'Ctrl').replace('Control', 'Ctrl');
}

// An app opened from the Dock or at sign-in gets a bare PATH on a Mac: Homebrew's tools, Claude Code and Tailscale
// would not be found by the server it starts.
function childPath(platform, current, home) {
  if (platform !== 'darwin') return current;
  const have = String(current || '').split(':').filter(Boolean);
  const more = ['/opt/homebrew/bin', '/usr/local/bin', home + '/.local/bin', home + '/.claude/local'];
  return have.concat(more.filter(p => !have.includes(p))).join(':');
}

// "/Users/x/Applications/Arthur.app/Contents/MacOS/Arthur" -> the .app folder ('' when not running from one).
function appBundle(execPath) {
  const i = execPath.indexOf('.app/Contents/MacOS/');
  return i < 0 ? '' : execPath.slice(0, i + 4);
}

// Start at sign-in on a Mac: a LaunchAgent that opens the app. `open` makes macOS treat Arthur as the app asking for
// the microphone.
function launchAgent(bundle) {
  const x = bundle.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.anantam.arthur</string>
  <key>ProgramArguments</key><array><string>/usr/bin/open</string><string>-g</string><string>${x}</string><string>--args</string><string>--background</string></array>
  <key>RunAtLoad</key><true/>
</dict></plist>
`;
}

// app.run's exit code when this computer's data was moved to another one (tools/move_home.py): don't restart it.
const MOVED = 78;

// The app from the DMG: what its Python needs to run the code inside the app and write nothing there (a changed file
// breaks the signature, and the next version replaces the app).
function bundleEnv(bundle, configPath) {
  return {
    PYTHONPATH: path.join(bundle.root, 'arthur'), PYTHONDONTWRITEBYTECODE: '1', PYTHONNOUSERSITE: '1', PYTHONUTF8: '1',
    AOS_ENV_FILE: path.join(bundle.home, '.env'), FACE_MODEL_DIR: path.join(bundle.root, 'models', 'face'),
    ARTHUR_DESKTOP_CONFIG: configPath,
  };
}

// Running from the disk image, or from the read-only place macOS opens a download from: nothing may point here.
function isTemporaryPlace(execPath) { return execPath.startsWith('/Volumes/') || execPath.includes('/AppTranslocation/'); }

// -- the secret file (.env), edited by the settings window ------------------------------------------------------
// Only these can be changed there. secret: the window is told that one is set, never what it is.
const ENV_FIELDS = {
  GROQ_API_KEY: { secret: true }, GEMINI_API_KEY: { secret: true }, CLOUDFLARE_ACCOUNT_ID: {}, CLOUDFLARE_API_TOKEN: { secret: true },
  OPENROUTER_API_KEY: { secret: true }, CEREBRAS_API_KEY: { secret: true }, MISTRAL_API_KEY: { secret: true },
  TELEGRAM_BOT_TOKEN: { secret: true }, TEAM_IDS: {}, HOME_CITY: {},
};

function readEnv(text) {             // the same reading as app/envfile.py: the first line for a name wins
  const out = {};
  for (const raw of String(text).split(/\r?\n/)) {
    const line = raw.trim(), i = line.indexOf('=');
    if (!line || line.startsWith('#') || i < 1) continue;
    const key = line.slice(0, i).trim();
    if (!(key in out)) out[key] = line.slice(i + 1).trim().replace(/^"+|"+$/g, '').replace(/^'+|'+$/g, '');
  }
  return out;
}

function writeEnv(text, changes) {   // every other line stays as it is, comments too
  const eol = text.includes('\r\n') ? '\r\n' : '\n';
  const lines = text.split(/\r?\n/);
  for (const [key, value] of Object.entries(changes)) {
    const v = String(value).trim();
    if (!/^[A-Z][A-Z0-9_]*$/.test(key) || /[\r\n\0]/.test(v)) throw new Error('A key must be on one line.');
    const at = lines.findIndex(l => !l.trim().startsWith('#') && l.split('=')[0].trim() === key && l.includes('='));
    if (at >= 0) lines[at] = `${key}=${v}`;
    else { if (lines[lines.length - 1] === '') lines.pop(); lines.push(`${key}=${v}`, ''); }
  }
  return lines.join(eol);
}

function envChanges(typed) {         // from the window: known names only, an empty box changes nothing
  const out = {};
  for (const key of Object.keys(ENV_FIELDS)) {
    const v = typed && typeof typed[key] === 'string' ? typed[key].trim() : '';
    if (v.length > 2000) throw new Error('That is too long for a key.');
    if (v) out[key] = v === '-' ? '' : v;
  }
  return out;
}

function envState(env) {
  const out = {};
  for (const [key, f] of Object.entries(ENV_FIELDS)) out[key] = f.secret ? { set: Boolean(env[key]) } : { set: Boolean(env[key]), value: env[key] || '' };
  return out;
}

// "Dhruva Goyal" -> "dhruva": what they sign in with (the rule in app/identity/service.py).
function accountId(name) {
  const id = String(name || '').normalize('NFKD').trim().split(/\s+/)[0].toLowerCase().replace(/[^a-z0-9_-]/g, '');
  return id.slice(0, 40) || 'founder';
}
function checkedAccount(typed) {
  const id = String(typed || '').trim().toLowerCase();
  if (!/^[a-z0-9][a-z0-9_-]{1,39}$/.test(id)) throw new Error('The sign-in name needs 2 to 40 letters or numbers, no spaces.');
  return id;
}

function inviteCode(text) { const m = /[?&]invite=([A-Za-z0-9_-]+)/.exec(String(text)); return m ? m[1] : ''; }

// The first web address in what a tool said, when it is Tailscale's (the only ones a tool asks people to open).
function tailscaleLink(text) { const m = /https:\/\/(?:login\.)?tailscale\.com\/[^\s"']+/.exec(String(text)); return m ? m[0].replace(/[.,]$/, '') : ''; }

// Server-sent events from the wake service, fed in whatever chunks the socket delivers.
class SSEParser {
  constructor(onEvent) { this.buf = ''; this.onEvent = onEvent; }
  push(chunk) {
    this.buf += chunk.toString('utf8').replace(/\r\n/g, '\n');
    let i;
    while ((i = this.buf.indexOf('\n\n')) >= 0) {
      const block = this.buf.slice(0, i); this.buf = this.buf.slice(i + 2);
      const data = block.split('\n').filter(l => l.startsWith('data:')).map(l => l.slice(5).trimStart()).join('\n');
      if (!data) continue;                              // keepalive comments
      try { this.onEvent(JSON.parse(data)); } catch (_) { /* a broken line is skipped, not fatal */ }
    }
  }
}

// Top centre of the screen the mouse is on, like a notch.
function notchBounds(workArea, width = 440, height = 230) {
  return { x: Math.round(workArea.x + (workArea.width - width) / 2), y: workArea.y, width, height };
}

// The wake word's line in "Check what works".
function wakeLine(status) {
  if (!status) return 'NOT YET  Wake word: the listening part has not started.';
  if (!status.mic) return 'NOT YET  Wake word: the microphone is switched off in the menu.';
  if (status.engine === 'none') return 'NOT YET  Wake word: nothing to hear the name with. The talk hotkey still works.';
  return 'OK  Wake word: listening for "Arthur". Say it once to be sure of the microphone.';
}

function trayState(status) {
  if (!status) return { icon: 'off', tip: 'Arthur: starting…' };
  if (!status.mic) return { icon: 'off', tip: 'Arthur: microphone OFF (nothing is heard)' };
  if (status.engine === 'none') return { icon: 'warn', tip: 'Arthur: no wake engine yet, use the hotkey' };
  const words = { idle: 'listening for "Arthur"', hearing: 'hearing…', maybe: 'did you call me?', awake: 'listening to you' };
  return { icon: 'on', tip: `Arthur: ${words[status.state] || status.state} (${status.engine})` };
}

function backoff(attempt) { return Math.min(30000, 1000 * 2 ** Math.min(attempt, 5)); }

// Only the app's own pages get the bridge's answers.
function sameOrigin(url, aosUrl) {
  try { return new URL(url).origin === new URL(aosUrl).origin; } catch (_) { return false; }
}

module.exports = { DEFAULTS, MOVED, mergeConfig, isLocalUrl, shouldStartServer, homeAddress, hotkeyLabel, childPath,
  appBundle, launchAgent, bundleEnv, isTemporaryPlace, ENV_FIELDS, readEnv, writeEnv, envChanges, envState, accountId,
  checkedAccount, inviteCode, tailscaleLink, pythonIn, SSEParser, notchBounds, trayState, wakeLine, backoff, sameOrigin };
