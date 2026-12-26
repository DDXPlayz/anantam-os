"""SQLite tables for accounts and sign-in. One file (IDENTITY_DB_PATH), separate from the journal so it can
be backed up and wiped on its own. Tokens and codes are stored only as SHA-256 hashes; face templates
only sealed (see vault.py). Thread-safe through one lock: every call is short.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY, display_name TEXT NOT NULL, email TEXT, role TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active', password_hash TEXT, created_at REAL NOT NULL, created_by TEXT,
  failed INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0, lockouts INTEGER NOT NULL DEFAULT 0,
  face_failed INTEGER NOT NULL DEFAULT 0, grants TEXT NOT NULL DEFAULT '[]', denies TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS sessions (
  sid_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL, method TEXT NOT NULL, created_at REAL NOT NULL,
  expires_at REAL NOT NULL, last_seen REAL NOT NULL, strong_at REAL NOT NULL DEFAULT 0,
  revoked INTEGER NOT NULL DEFAULT 0, ip TEXT, agent TEXT, label TEXT
);
CREATE TABLE IF NOT EXISTS passkeys (
  cred_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, public_key BLOB NOT NULL, sign_count INTEGER NOT NULL,
  transports TEXT, nickname TEXT, created_at REAL NOT NULL, last_used REAL
);
CREATE TABLE IF NOT EXISTS faces (
  account_id TEXT PRIMARY KEY, sealed BLOB NOT NULL, model TEXT NOT NULL, consent TEXT NOT NULL,
  created_at REAL NOT NULL, last_used REAL
);
CREATE TABLE IF NOT EXISTS devices (
  token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL, label TEXT, created_at REAL NOT NULL,
  last_used REAL, revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS codes (
  code_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, account_id TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}',
  created_by TEXT, created_at REAL NOT NULL, expires_at REAL, used_at REAL
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  target TEXT NOT NULL, result TEXT NOT NULL, detail TEXT, ip TEXT
);
CREATE INDEX IF NOT EXISTS sessions_account ON sessions(account_id);
CREATE INDEX IF NOT EXISTS audit_at ON audit(at);
"""


class Store:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            if path != ":memory:":
                self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    def q(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict[str, Any] | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            return self.db.execute(sql, args).rowcount

    def audit(self, actor: str, action: str, target: str, result: str, detail: str = "", ip: str = "") -> None:
        self.x("INSERT INTO audit(at, actor, action, target, result, detail, ip) VALUES (?,?,?,?,?,?,?)",
               (time.time(), actor, action, target, result, detail[:500], ip))

    @staticmethod
    def dumps(v: Any) -> str:
        return json.dumps(v, sort_keys=True)
