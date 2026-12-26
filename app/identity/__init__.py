"""Accounts, sign-in and access for the dashboard (ADR-0012).

  store.py     SQLite tables: accounts, sessions, passkeys, sealed face templates, devices, invites, audit
  vault.py     password hashing (scrypt) and sealing biometric templates (AES-256-GCM)
  service.py   the rules: sign-in, lockout, rate limits, sessions, recovery, invites, roles, audit
  passkeys.py  WebAuthn (Face ID on phones, fingerprint / Windows Hello on computers and iPads)
  face.py      opt-in face sign-in on this server: OpenCV YuNet + SFace, head-turn liveness
"""
