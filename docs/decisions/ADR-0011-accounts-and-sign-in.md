# ADR-0011: Accounts, sign-in and access on the dashboard

Date: 5 Dec 2026. Status: proposed (PR on branch `claude/project-thread-1yz47s`).

## Context

The command center showed a "Gaze" face check, a passkey button and a magic-link tab that did nothing real:
the face check compared pixel patches in browser storage, and the passkey and link buttons switched the
displayed operator without any check. The founder asked that nothing on the dashboard be decorative: real
accounts, roles and per-account access; opt-in face sign-in at account creation; passkeys (Face ID on phones,
fingerprint on computers and iPads); normal login with lockout, recovery and an audit log. He named the open
source Gaze project (github.com/OwenCope/Gaze) as the face sign-in to follow, including its look.

## Decision

1. **One identity service** (`app/identity/`): SQLite tables for accounts, server-side sessions, passkeys,
   sealed face templates, trusted devices, one-time codes and an audit log (`IDENTITY_DB_PATH`, default next
   to the journal). Tokens and codes are stored as SHA-256 hashes only.
2. **Sessions** stay in the `aos_session` cookie, now `v2|<random id>|<HMAC>` pointing at a server-side
   session (12 h, revocable, listed per account). The existing CSRF header is unchanged. The chat link
   ("dashboard" to the PA) still works and creates the person's account on first use; their access stays
   managed in chat (role `chat`) until a manager picks a role.
3. **Methods and trust.** Passkeys (WebAuthn via py_webauthn, discoverable credentials, user verification
   required) and passwords (scrypt) are *strong*. Recovery codes (10, one-time) are strong and reset the
   password. The chat link and face sign-in give everyday access only. Security changes (passwords, passkeys,
   face, devices, other people's access) need a strong sign-in in the last 15 minutes; the page asks for the
   passkey or password and retries (HTTP 428).
4. **Lockout and rate limits.** 5 misses lock an account for 15 minutes, doubling per lockout up to 24 hours;
   a passkey sign-in or a manager unlocks it. 30 sign-in attempts per address per 10 minutes. 5 face misses
   switch face sign-in off until a strong sign-in. Unknown accounts and wrong passwords get the same message.
5. **Roles and access.** Roles are the existing permission templates; each account can have extra grants
   and denies on top. Every change is pushed into `AccessControl.set_exact`, so the chat, the gate and the
   dashboard read the same table. Nobody can give access they don't hold; founder access is never given
   from the dashboard (only the first account, through `python -m app.identity.admin founder`), matching the
   chat rule ("acting founder" stays the way to delegate). Invites and reset links are one-time links the
   manager shares; nothing is emailed or sent by the system, so no new outbound path bypasses `gate.check`.
6. **Face sign-in** runs on Anantam's own server with OpenCV's YuNet (detection) and SFace (embedding),
   both Apache-2.0, fetched once with `python -m app.identity.face_models` and pinned by SHA-256 on first
   fetch. It is not an AI call (no router), and frames are processed in memory and never stored. The
   averaged 128-number template is sealed with AES-256-GCM (key `IDENTITY_KEY`, or HKDF from
   `DASHBOARD_SECRET`), bound to the account id. Opt-in with an explicit consent text, deletable by the
   person at any time, deleted with the account. It works only on a device the person trusted after a
   passkey or password sign-in (a 180-day device cookie): the device is the second factor.
7. **Liveness**: a random left/right head-turn order; each frame must hold exactly one matching face; the
   nose must move sideways relative to the eyes by a real amount. A flat photo or a screen keeps that ratio
   when turned, so it fails; identical frames fail. Limits, stated in the UI: a video of the person turning,
   a good mask or a bent photo can pass. That is why face sign-in is everyday access on trusted devices only.
8. **Why not Gaze's engine.** Gaze is MIT but a Swift app for the Mac lock screen, and its recognition model
   is InsightFace ArcFace, whose weights are non-commercial research only (Gaze's own NOTICE says so). We keep
   its ideas (movement prompt, password always works, encrypted local templates) and recreate its look: the
   notch panel that grows from the top edge with flared corners, and the rounded-square head with capsule
   eyes that turns, smiles into a tick on success and frowns on failure. Redrawn in SVG/CSS in A.R.T.H.U.R.'s
   black and blood red (`app/dashboard/auth-kit.js`); no Gaze code or art is copied, and Gaze is credited.
   Gaze's "native" Face ID-style clips are not used.
9. **Pages.** `/login` (public, responsive, self-contained) does face, passkey, password, recovery, and
   invite/reset setup with recovery codes, passkey and face enrolment. The command center's account modal,
   Team & Access page and security settings call the same API. `/login/auth-kit.js` is the shared client
   for any other page (the mobile design included).

## Consequences

- The old browser-only "Gaze" and the fake passkey/magic-link switches are gone.
- New dependency: `webauthn` (BSD) with `cryptography`, `cbor2`, `pyOpenSSL`, `pyasn1`.
- Passkeys need the real https domain (`PUBLIC_BASE_URL`) or `localhost`; a passkey made on one domain does
  not work on another.
- Still to verify by hand: face sign-in with a real camera and the real models (the cloud check used a
  stand-in engine), and passkeys on a real iPhone/Android and a Windows Hello or Touch ID machine.
