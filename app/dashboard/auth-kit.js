/* Anantam OS sign-in kit: shared by /login, the command center and the mobile pages (ADR-0011).
 *
 *   AOSAuth.api(method, url, body)         JSON call with the page's CSRF token; throws Error(detail) with .status
 *   AOSAuth.passkeyGet(options) / passkeyCreate(options)    WebAuthn ceremonies, JSON in and out
 *   AOSAuth.Notch                          the face sign-in panel that drops from the top of the screen
 *   AOSAuth.Camera                         camera + the head-turn capture the server's liveness check expects
 *
 * The notch panel and face mark recreate the look of Gaze (github.com/OwenCope/Gaze, MIT, (c) Owen Cope):
 * the panel grows out of the top edge with flared top corners (an idea Gaze credits to Glance by Jonathan
 * Zhou, MIT), and the mark is Gaze's rounded-square head with capsule eyes that turns, smiles on success and
 * frowns on failure. Redrawn here in SVG and CSS in A.R.T.H.U.R.'s black and blood red; no Gaze code or art
 * files are copied. Frames go only to this server, never anywhere else.
 */
(function () {
  'use strict';
  const RED = '#FF1F2D', RED_HOT = '#FF4A4F', RED_DEEP = '#D00018';
  let CSRF = '';

  async function api(method, url, body) {
    const opts = { method, credentials: 'same-origin', headers: { 'Accept': 'application/json' } };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    if (CSRF && method !== 'GET') opts.headers['X-CSRF'] = CSRF;
    const r = await fetch(url, opts);
    let data = {};
    try { data = await r.json(); } catch (_) { /* empty body */ }
    if (data && data.csrf) CSRF = data.csrf;
    if (!r.ok) {
      const e = new Error((data && data.detail) || `Request failed (${r.status})`);
      e.status = r.status; throw e;
    }
    return data;
  }

  // -- WebAuthn -------------------------------------------------------------------------------------------
  function b64uToBuf(s) {
    const pad = '='.repeat((4 - s.length % 4) % 4);
    const bin = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(bin, c => c.charCodeAt(0)).buffer;
  }
  function bufToB64u(buf) {
    let s = ''; new Uint8Array(buf).forEach(b => { s += String.fromCharCode(b); });
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  function supportsPasskeys() { return !!(window.PublicKeyCredential && navigator.credentials); }

  async function passkeyGet(o) {
    const publicKey = Object.assign({}, o, {
      challenge: b64uToBuf(o.challenge),
      allowCredentials: (o.allowCredentials || []).map(c => Object.assign({}, c, { id: b64uToBuf(c.id) })),
    });
    const c = await navigator.credentials.get({ publicKey });
    return {
      id: c.id, rawId: bufToB64u(c.rawId), type: c.type, clientExtensionResults: {},
      response: {
        clientDataJSON: bufToB64u(c.response.clientDataJSON), authenticatorData: bufToB64u(c.response.authenticatorData),
        signature: bufToB64u(c.response.signature),
        userHandle: c.response.userHandle ? bufToB64u(c.response.userHandle) : null,
      },
    };
  }
  async function passkeyCreate(o) {
    const publicKey = Object.assign({}, o, {
      challenge: b64uToBuf(o.challenge),
      user: Object.assign({}, o.user, { id: b64uToBuf(o.user.id) }),
      excludeCredentials: (o.excludeCredentials || []).map(c => Object.assign({}, c, { id: b64uToBuf(c.id) })),
    });
    const c = await navigator.credentials.create({ publicKey });
    return {
      id: c.id, rawId: bufToB64u(c.rawId), type: c.type, clientExtensionResults: {},
      response: {
        clientDataJSON: bufToB64u(c.response.clientDataJSON), attestationObject: bufToB64u(c.response.attestationObject),
        transports: c.response.getTransports ? c.response.getTransports() : [],
      },
    };
  }
  async function passkeySignIn(extra) {
    const req = await api('POST', '/api/v1/auth/passkey/begin', {});
    const credential = await passkeyGet(req.options);
    return api('POST', '/api/v1/auth/passkey/finish', Object.assign({ token: req.token, credential }, extra || {}));
  }
  async function passkeyConfirm() {
    const req = await api('POST', '/api/v1/auth/passkey/begin', {});
    const credential = await passkeyGet(req.options);
    return api('POST', '/api/v1/auth/confirm/passkey', { token: req.token, credential });
  }
  async function passkeyAdd(nickname) {
    const req = await api('POST', '/api/v1/auth/passkeys/begin', {});
    const credential = await passkeyCreate(req.options);
    return api('POST', '/api/v1/auth/passkeys/finish', { token: req.token, credential, nickname: nickname || deviceName() });
  }
  function deviceName() {
    const ua = navigator.userAgent;
    if (/iPhone/.test(ua)) return 'iPhone'; if (/iPad/.test(ua)) return 'iPad'; if (/Android/.test(ua)) return 'Android phone';
    if (/Mac OS X/.test(ua)) return 'Mac'; if (/Windows/.test(ua)) return 'Windows PC'; return 'This device';
  }

  // -- the notch panel and face mark ---------------------------------------------------------------------------
  const CSS = `
  .aos-notch{position:fixed;top:0;left:50%;transform:translateX(-50%);z-index:80;pointer-events:none;
    font-family:'Rajdhani',system-ui,sans-serif}
  .aos-notch-body{position:relative;background:#000;width:190px;height:34px;border-radius:0 0 18px 18px;
    transition:width .52s cubic-bezier(.34,1.42,.5,1),height .52s cubic-bezier(.34,1.42,.5,1),border-radius .52s ease;
    box-shadow:inset 0 -1px 0 rgba(255,31,45,.28),0 10px 30px rgba(208,0,24,.12);overflow:visible}
  .aos-notch.open .aos-notch-body{width:300px;height:178px;border-radius:0 0 42px 42px;
    box-shadow:inset 0 -1px 0 rgba(255,31,45,.35),0 18px 60px rgba(208,0,24,.28)}
  .aos-notch-body::before,.aos-notch-body::after{content:'';position:absolute;top:0;width:14px;height:14px;
    transition:width .52s,height .52s}
  .aos-notch-body::before{left:-14px;background:radial-gradient(circle at 0 100%,transparent 13.5px,#000 14px)}
  .aos-notch-body::after{right:-14px;background:radial-gradient(circle at 100% 100%,transparent 13.5px,#000 14px)}
  .aos-notch.open .aos-notch-body::before{left:-22px;width:22px;height:22px;background:radial-gradient(circle at 0 100%,transparent 21.5px,#000 22px)}
  .aos-notch.open .aos-notch-body::after{right:-22px;width:22px;height:22px;background:radial-gradient(circle at 100% 100%,transparent 21.5px,#000 22px)}
  .aos-notch-lock{position:absolute;top:10px;left:16px;width:12px;height:14px;color:${RED_HOT};transition:opacity .3s}
  .aos-notch-mini{position:absolute;top:7px;right:14px;width:20px;height:20px;opacity:1;transition:opacity .25s}
  .aos-notch.open .aos-notch-mini{opacity:0}
  .aos-notch-content{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
    gap:8px;padding-top:12px;opacity:0;transition:opacity .22s ease}
  .aos-notch.open .aos-notch-content{opacity:1;transition:opacity .3s ease .2s}
  .aos-notch-mark{width:86px;height:86px}
  .aos-notch-text{font-size:13px;letter-spacing:.06em;color:#E9E9EC;min-height:16px;text-align:center;padding:0 18px;
    font-weight:600}
  .aos-notch-sub{font-family:'Share Tech Mono',ui-monospace,monospace;font-size:9px;letter-spacing:.24em;color:${RED_HOT};
    text-transform:uppercase}
  .aos-notch.shake .aos-notch-body{animation:aosShake .5s cubic-bezier(.36,.07,.19,.97)}
  @keyframes aosShake{10%,90%{transform:translateX(-2px)}20%,80%{transform:translateX(4px)}30%,50%,70%{transform:translateX(-8px)}40%,60%{transform:translateX(8px)}}
  .aos-mark svg{width:100%;height:100%;overflow:visible}
  @media (prefers-reduced-motion: reduce){.aos-notch-body,.aos-notch-content{transition:none!important}}
  `;
  function injectCss() {
    if (document.getElementById('aos-auth-kit-css')) return;
    const s = document.createElement('style'); s.id = 'aos-auth-kit-css'; s.textContent = CSS; document.head.appendChild(s);
  }

  const LOCK_SVG = (open) => `<svg viewBox="0 0 12 14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round">
    <rect x="1" y="6" width="10" height="7.2" rx="2" fill="currentColor" stroke="none"/>
    <path d="${open ? 'M3.4 6V3.9a2.6 2.6 0 0 1 5-1' : 'M3.4 6V4a2.6 2.6 0 0 1 5.2 0v2'}"/></svg>`;

  function ease(x) { x = Math.min(1, Math.max(0, x)); return x * x * x * (x * (x * 6 - 15) + 10); }

  /** Gaze's head: a rounded square with capsule eyes that breathes, looks, turns, smiles and frowns. */
  class FaceMark {
    constructor(host) {
      this.host = host; host.classList.add('aos-mark');
      host.innerHTML = `<svg viewBox="0 0 100 100" aria-hidden="true">
        <defs><linearGradient id="aosShell" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stop-color="#121214"/><stop offset=".55" stop-color="#070708"/><stop offset="1" stop-color="#0c0c0e"/></linearGradient>
          <filter id="aosGlow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="1.6"/></filter></defs>
        <g class="m-root">
          <rect class="m-shell" x="4.5" y="4.5" width="91" height="91" rx="33" fill="url(#aosShell)"/>
          <rect x="5.25" y="5.25" width="89.5" height="89.5" rx="32.3" fill="none" stroke="${RED}" stroke-opacity=".7" stroke-width="1.5"/>
          <ellipse cx="23" cy="19" rx="11.5" ry="3" fill="#fff" fill-opacity=".16" filter="url(#aosGlow)" transform="rotate(-35 23 19)"/>
          <g class="m-eyes"><rect class="m-eye l" x="30" y="34.5" width="12.5" height="25" rx="6.25" fill="#fff"/>
            <rect class="m-eye r" x="57.5" y="34.5" width="12.5" height="25" rx="6.25" fill="#fff"/></g>
          <path class="m-mouth" d="" fill="none" stroke="#fff" stroke-linecap="round" stroke-width="3.2"/>
          <rect class="m-open" x="42" y="64" width="16" height="19" rx="8" fill="#fff" opacity="0"/>
          <g class="m-ok" opacity="0"><circle cx="50" cy="50" r="28.75" fill="none" stroke="${RED_HOT}" stroke-width="4.5"/>
            <path d="M39.5 51 L47.7 59.5 L62 41.8" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/></g>
        </g></svg>`;
      this.svg = host.querySelector('svg'); this.root = host.querySelector('.m-root');
      this.eyes = host.querySelector('.m-eyes'); this.eyeL = host.querySelector('.m-eye.l'); this.eyeR = host.querySelector('.m-eye.r');
      this.mouth = host.querySelector('.m-mouth'); this.openMouth = host.querySelector('.m-open'); this.ok = host.querySelector('.m-ok');
      this.shell = host.querySelector('.m-shell');
      this.pose = { turn: 0, nod: 0, eyes: 1, mouth: 0, gaze: 0, expr: 0, breath: 0 };
      this.from = Object.assign({}, this.pose); this.motion = 'resting'; this.t0 = performance.now();
      this.reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      this.tick = this.tick.bind(this); requestAnimationFrame(this.tick);
    }
    set(motion) { if (motion === this.motion) return; this.from = Object.assign({}, this.pose); this.motion = motion; this.t0 = performance.now(); }
    target(t) {
      const p = { turn: 0, nod: 0, eyes: 1, mouth: 0, gaze: 0, expr: 0, breath: Math.sin(t * 2 * Math.PI / 3.2) };
      const blinkAt = t % 4.2; if (blinkAt > 3.95) p.eyes = 0.12 + Math.abs(blinkAt - 4.075) * 7;
      switch (this.motion) {
        case 'scanning': p.gaze = Math.sin(t * 2.3) * 0.55; break;
        case 'turnLeft': p.turn = -ease(t / 0.55) * 0.95 + (t > 1.6 ? ease((t - 1.6) / 0.5) * 0.95 : 0); break;
        case 'turnRight': p.turn = ease(t / 0.55) * 0.95 - (t > 1.6 ? ease((t - 1.6) / 0.5) * 0.95 : 0); break;
        case 'nod': p.nod = Math.sin(Math.min(t, 1.2) / 1.2 * Math.PI) * 0.9; break;
        case 'accepted': p.expr = ease(t / 0.45); p.eyes = 1; break;
        case 'rejected': p.expr = -ease(t / 0.35); p.turn = Math.sin(t * 26) * 0.18 * Math.max(0, 1 - t / 0.6); break;
        default: break;
      }
      return p;
    }
    tick(now) {
      if (!this.host.isConnected) return;
      const t = (now - this.t0) / 1000;
      let p = this.target(this.reduce ? 10 : t);
      if (t < 0.14) { const k = ease(t / 0.14); const f = this.from; p = Object.fromEntries(Object.keys(p).map(k2 => [k2, f[k2] + (p[k2] - f[k2]) * k])); }
      this.pose = p; this.draw(p, t);
      requestAnimationFrame(this.tick);
    }
    draw(p, t) {
      const ok = this.motion === 'accepted' ? ease((t - 0.35) / 0.4) : 0;
      const fail = Math.max(0, -p.expr);
      const tilt = -3 + p.turn * 2 + Math.min(0, p.expr) * 3;
      this.svg.style.transform = `perspective(115px) translateX(${p.turn * 4}px) rotateY(${p.turn * 28}deg) rotateX(${-p.nod * 22}deg) rotate(${tilt}deg) scale(${1 + p.breath * 0.014})`;
      this.shell.style.opacity = String(1 - 0.45 * fail);
      const eh = Math.max(0.06, p.eyes * (1 - fail * 0.26));
      const ex = 10 * (p.turn + p.gaze), ey = p.nod * 4.5 - p.mouth * 9;
      this.eyes.setAttribute('transform', `translate(${ex} ${ey})`);
      this.eyes.style.opacity = String(1 - ok * 0.85);
      [[this.eyeL, 18], [this.eyeR, -18]].forEach(([el, a]) => {
        el.setAttribute('transform', `rotate(${fail * a} ${el === this.eyeL ? 36.25 : 63.75} 47) translate(0 ${47 * (1 - eh)}) scale(1 ${eh})`);
      });
      const c = p.expr, x0 = 38.5 + 10 * p.turn, w = 23, mid = 70.5 + Math.max(0, c) * 3.5;
      const edge = mid - c * 15 * 0.24;
      this.mouth.setAttribute('d', `M${x0} ${edge} Q${x0 + w / 2} ${mid + c * 15 * 0.72} ${x0 + w} ${edge}`);
      this.mouth.setAttribute('stroke-width', c > 0 ? 4.4 : 3.2);
      this.mouth.style.opacity = String(Math.abs(c) * (1 - ok));
      this.openMouth.style.opacity = String(p.mouth * (1 - ok));
      this.ok.style.opacity = String(ok);
      this.ok.setAttribute('transform', `translate(50 50) scale(${0.82 + 0.18 * ok}) translate(-50 -50)`);
    }
  }

  class Notch {
    constructor(parent) {
      injectCss();
      this.el = document.createElement('div'); this.el.className = 'aos-notch'; this.el.setAttribute('role', 'status');
      this.el.innerHTML = `<div class="aos-notch-body"><div class="aos-notch-lock">${LOCK_SVG(false)}</div>
        <div class="aos-notch-mini"></div>
        <div class="aos-notch-content"><div class="aos-notch-sub">A.R.T.H.U.R. · FACE</div>
          <div class="aos-notch-mark"></div><div class="aos-notch-text" aria-live="polite"></div></div></div>`;
      (parent || document.body).appendChild(this.el);
      this.mark = new FaceMark(this.el.querySelector('.aos-notch-mark'));
      this.mini = new FaceMark(this.el.querySelector('.aos-notch-mini'));
      this.text = this.el.querySelector('.aos-notch-text'); this.lock = this.el.querySelector('.aos-notch-lock');
    }
    open() { this.el.classList.add('open'); }
    close() { this.el.classList.remove('open'); }
    say(t) { this.text.textContent = t || ''; }
    phase(motion, text) {
      this.mark.set(motion); this.mini.set(motion === 'accepted' || motion === 'rejected' ? motion : 'resting');
      if (text !== undefined) this.say(text);
      this.lock.innerHTML = LOCK_SVG(motion === 'accepted');
      if (motion === 'rejected') { this.el.classList.remove('shake'); void this.el.offsetWidth; this.el.classList.add('shake'); }
    }
    remove() { this.el.remove(); }
  }

  // -- the camera and the head-turn capture -------------------------------------------------------------------------
  class Camera {
    constructor(video) { this.video = video; this.stream = null; this.canvas = document.createElement('canvas'); }
    async start() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('This browser has no camera access here (it needs https).');
      this.stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user', width: { ideal: 640 }, height: { ideal: 480 } }, audio: false });
      this.video.srcObject = this.stream; this.video.muted = true; this.video.playsInline = true;
      await this.video.play();
    }
    stop() { if (this.stream) this.stream.getTracks().forEach(t => t.stop()); this.stream = null; if (this.video) this.video.srcObject = null; }
    frame() {
      const v = this.video, w = 480, h = Math.round(w * (v.videoHeight || 480) / (v.videoWidth || 640));
      this.canvas.width = w; this.canvas.height = h;
      this.canvas.getContext('2d').drawImage(v, 0, 0, w, h);
      return this.canvas.toDataURL('image/jpeg', 0.82).split(',')[1];
    }
    /** Centre, the first turn, back, the second turn, back: the order the server picked. */
    async capture(steps, onStep) {
      const wait = ms => new Promise(r => setTimeout(r, ms));
      const frames = [];
      const grab = async (n, gap) => { for (let i = 0; i < n; i++) { frames.push(this.frame()); await wait(gap); } };
      onStep('center'); await wait(350); await grab(2, 180);
      for (const s of steps) { onStep(s); await wait(450); await grab(4, 210); onStep('back'); await wait(380); await grab(1, 120); }
      return frames.slice(0, 16);
    }
  }

  const PROMPTS = { center: ['scanning', 'Look at the screen'], left: ['turnLeft', 'Slowly turn your head left'],
    right: ['turnRight', 'Slowly turn your head right'], back: ['scanning', 'And back to the centre'] };

  /** The whole face ceremony on a notch: kind 'login' or 'enroll'. Resolves with the server's answer. */
  async function faceCeremony(kind, notch, video, opts) {
    opts = opts || {};
    const cam = new Camera(video);
    notch.open(); notch.phase('scanning', 'Starting the camera');
    try {
      await cam.start();
      const begin = await api('POST', kind === 'enroll' ? '/api/v1/auth/face/enroll/begin' : '/api/v1/auth/face/begin', {});
      const frames = await cam.capture(begin.steps, s => notch.phase(PROMPTS[s][0], PROMPTS[s][1]));
      notch.phase('scanning', 'Checking');
      const url = kind === 'enroll' ? '/api/v1/auth/face/enroll/finish' : '/api/v1/auth/face/finish';
      const out = await api('POST', url, { token: begin.token, frames, consent: !!opts.consent });
      notch.phase('accepted', kind === 'enroll' ? 'Face sign-in is set up' : 'Welcome back');
      return out;
    } catch (e) {
      notch.phase('rejected', e.name === 'NotAllowedError' ? 'Camera permission was refused' : e.message);
      throw e;
    } finally { cam.stop(); }
  }

  window.AOSAuth = {
    api, setCsrf: t => { CSRF = t || ''; }, csrf: () => CSRF, supportsPasskeys, passkeyGet, passkeyCreate,
    passkeySignIn, passkeyConfirm, passkeyAdd, deviceName, Notch, FaceMark, Camera, faceCeremony,
    colours: { RED, RED_HOT, RED_DEEP },
  };
})();
