'use strict';
// The parts of the tray app that are plain logic, kept apart from Electron so `node --test` can check them.
const path = require('path');

const DEFAULTS = {
  aosUrl: 'http://127.0.0.1:8000', repoDir: '..', python: '', startServer: true, startOnLogin: true,
  hotkey: 'Control+Alt+A', micHotkey: 'Control+Alt+M',
  wake: { phrase: 'arthur', port: 8765, mic_on: true, act_at: 0.8, confirm_at: 0.55 },
};

// ARTHUR_SERVER_URL (environment) wins over aosUrl in the settings file: point it at the Oracle server and this PC
// only shows Arthur, it never runs a second copy (two copies would both poll Telegram and send every brief twice).
function mergeConfig(raw, appDir, env = process.env) {
  const cfg = Object.assign({}, DEFAULTS, raw || {});
  cfg.wake = Object.assign({}, DEFAULTS.wake, (raw && raw.wake) || {});
  if (env && env.ARTHUR_SERVER_URL) cfg.aosUrl = env.ARTHUR_SERVER_URL;
  cfg.aosUrl = String(cfg.aosUrl).replace(/\/+$/, '');
  const u = new URL(cfg.aosUrl);                       // throws on a bad address: better at start than later
  if (!['http:', 'https:'].includes(u.protocol)) throw new Error('aosUrl must be http or https');
  cfg.repoDir = path.resolve(appDir, cfg.repoDir);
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

module.exports = { DEFAULTS, mergeConfig, isLocalUrl, shouldStartServer, pythonIn, SSEParser, notchBounds, trayState, backoff, sameOrigin };
