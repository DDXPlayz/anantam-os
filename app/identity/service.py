"""The rules for accounts and sign-in (ADR-0012).

Sign-in methods and how much they are trusted:
  passkey   strong. Face ID / Touch ID / Windows Hello unlock a key that never leaves the device.
  password  strong enough to manage your own account; 5 misses lock the account (15 min, doubling, max 24 h).
  recovery  one of 10 one-time codes; sets a new password and signs every other session out.
  link      the PA's one-time chat link. Ordinary access only.
  face      opt-in convenience: only on a device the person already trusted with a passkey or password,
            only after a head-turn liveness check. A video or a mask can pass that, so approving, resuming, giving
            access, showing faces and downloading people's details ask for more (app/identity/assurance.py).
Security changes (password, passkeys, face, devices, other people's access) need a "strong" sign-in in
the last 15 minutes: a passkey, a password or a recovery code. Face and link sessions are asked to
confirm with a passkey or password first.

Roles are the existing permission templates; per-account grants and denies sit on top. Founder access is
never handed out here except to the very first account (bootstrap), matching the chat rules.
"""
from __future__ import annotations

import secrets
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field

from app.access.permissions import PERMISSIONS, TEMPLATES
from app.identity.store import Store
from app.identity.vault import check_password_strength, hash_password, token_hash, verify_password, WeakPassword

SESSION_TTL = 12 * 3600
STRONG_WINDOW = 15 * 60
LOCK_AFTER = 5
LOCK_BASE = 15 * 60
LOCK_MAX = 24 * 3600
FACE_LOCK_AFTER = 5
INVITE_TTL = 7 * 86400
RESET_TTL = 24 * 3600
RATE_WINDOW = 10 * 60
RATE_MAX = 30                     # sign-in attempts per address per 10 minutes, all methods together
STRONG_METHODS = {"passkey", "password", "recovery", "setup"}
ROLE_CHAT = "chat"                # access managed from chat (wiring_accounts); the dashboard does not override it
ROLES = [r for r in TEMPLATES if r != "founder"]


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _code() -> str:
    raw = secrets.token_hex(5).upper()
    return f"{raw[:5]}-{raw[5:]}"


@dataclass
class Identity:
    store: Store
    clock: Callable[[], float] = time.time
    on_access_change: Callable[[str, set[str] | None], None] | None = None   # (account, permissions or None=remove)
    _hits: dict[str, deque] = field(default_factory=lambda: defaultdict(deque))

    # -- rate limit and audit -------------------------------------------------------------------------------
    def throttle(self, key: str, limit: int = RATE_MAX, window: int = RATE_WINDOW) -> None:
        now, q = self.clock(), self._hits[key]
        while q and q[0] < now - window:
            q.popleft()
        if len(q) >= limit:
            self.store.audit("?", "auth.rate_limited", key, "refused")
            raise AuthError("Too many attempts from here. Wait a few minutes and try again.", 429)
        q.append(now)

    def audit(self, actor: str, action: str, target: str, result: str = "ok", detail: str = "", ip: str = "") -> None:
        self.store.audit(actor, action, target, result, detail, ip)

    def audit_log(self, limit: int = 200, account: str | None = None) -> list[dict]:
        if account:
            return self.store.q("SELECT * FROM audit WHERE actor=? OR target=? ORDER BY id DESC LIMIT ?",
                                (account, account, limit))
        return self.store.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))

    # -- accounts -------------------------------------------------------------------------------------------
    def get(self, account_id: str) -> dict | None:
        return self.store.one("SELECT * FROM accounts WHERE id=?", (account_id,))

    def count(self) -> int:
        return self.store.one("SELECT COUNT(*) AS n FROM accounts")["n"]

    def permissions(self, account_id: str) -> set[str] | None:
        """What this account may do, or None when access is managed from chat."""
        a = self.get(account_id)
        if a is None or a["status"] == "disabled":
            return set()
        if a["role"] == ROLE_CHAT:
            return None
        base = set(TEMPLATES.get(a["role"], set()))
        grants = set(self.store_json(a["grants"])) - {"decisions.founder"}
        return (base | grants) - set(self.store_json(a["denies"]))

    @staticmethod
    def store_json(raw: str) -> list:
        import json
        return json.loads(raw or "[]")

    def _sync(self, account_id: str) -> None:
        if self.on_access_change is None:
            return
        a = self.get(account_id)
        if a is None:
            self.on_access_change(account_id, set())
        elif a["role"] != ROLE_CHAT:
            self.on_access_change(account_id, self.permissions(account_id) or set())

    def sync_all(self) -> None:
        for a in self.store.q("SELECT id FROM accounts"):
            self._sync(a["id"])

    def public(self, a: dict) -> dict:
        perms = self.permissions(a["id"])
        return {
            "id": a["id"], "name": a["display_name"], "email": a["email"], "role": a["role"], "status": a["status"],
            "created_at": a["created_at"], "locked": a["locked_until"] > self.clock(),
            "grants": self.store_json(a["grants"]), "denies": self.store_json(a["denies"]),
            "permissions": sorted(perms) if perms is not None else None,
            "has_password": bool(a["password_hash"]),
            "passkeys": self.store.one("SELECT COUNT(*) AS n FROM passkeys WHERE account_id=?", (a["id"],))["n"],
            "face": bool(self.store.one("SELECT 1 AS y FROM faces WHERE account_id=?", (a["id"],))),
        }

    def list_accounts(self) -> list[dict]:
        return [self.public(a) for a in self.store.q("SELECT * FROM accounts ORDER BY created_at")]

    def _check_role(self, by_perms: set[str], role: str) -> None:
        if role == "founder" or role not in TEMPLATES and role != ROLE_CHAT:
            raise AuthError("Unknown role." if role != "founder" else
                            "Founder access is never given from the dashboard. Use 'acting founder' in chat.", 400)
        if role != ROLE_CHAT and not TEMPLATES[role] <= by_perms:
            raise AuthError("You can't give a role with more access than you have.", 403)

    def ensure_account(self, person: str, name: str | None = None) -> dict:
        """A team member who signs in with the chat link gets an account; their access stays managed in chat."""
        a = self.get(person)
        if a is None:
            first = self.count() == 0
            self.store.x("INSERT INTO accounts(id, display_name, role, status, created_at, created_by) "
                         "VALUES (?,?,?,?,?,?)", (person, name or person.title(), ROLE_CHAT, "active",
                                                  self.clock(), "chat-link"))
            self.audit("chat-link", "account.create", person, detail="first sign-in with the chat link"
                       + (" (first account)" if first else ""))
            a = self.get(person)
        return a

    def bootstrap_founder(self, person: str, name: str, password: str, ip: str = "") -> str:
        """First run only: the founder's own account, from the setup page or the command line."""
        if self.count() > 0:
            raise AuthError("Setup is already done. Sign in instead.", 409)
        check_password_strength(password, person)
        self.store.x("INSERT INTO accounts(id, display_name, role, status, password_hash, created_at, created_by) "
                     "VALUES (?,?,?,?,?,?,?)", (person, name, "founder", "active", hash_password(password),
                                                self.clock(), "setup"))
        self.audit(person, "account.bootstrap", person, ip=ip)
        self._sync(person)
        return self.new_session(person, "setup", ip=ip)

    def founder_setup(self, person: str, name: str) -> str:
        """Command line only (app/identity/admin.py): a one-time link for the founder's own account."""
        a = self.get(person)
        if self.store.one("SELECT 1 AS y FROM accounts WHERE role='founder' AND status='active' AND password_hash "
                          "IS NOT NULL AND id<>?", (person,)):
            raise AuthError("A founder account is already set up; it can invite people from the dashboard.", 409)
        if a is None:
            self.store.x("INSERT INTO accounts(id, display_name, role, status, created_at, created_by) "
                         "VALUES (?,?,?,?,?,?)", (person, name, "founder", "invited", self.clock(), "setup"))
        else:
            self.store.x("UPDATE accounts SET role='founder', display_name=? WHERE id=?", (name, person))
        self.audit("setup", "account.founder_setup", person)
        self._sync(person)
        return self._new_code("reset" if a and a["password_hash"] else "invite", person, "setup", RESET_TTL)

    def invite(self, by: str, by_perms: set[str], person: str, name: str, role: str, email: str | None = None) -> str:
        if "people.manage" not in by_perms:
            raise AuthError("You need 'manage people' to invite someone.", 403)
        person = person.strip().lower().replace(" ", "_")
        if not person or not person.replace("_", "").replace("-", "").isalnum() or len(person) > 40:
            raise AuthError("Use letters, numbers, - or _ for the account name.")
        self._check_role(by_perms, role)
        if self.get(person) is not None:
            raise AuthError("That account already exists.", 409)
        self.store.x("INSERT INTO accounts(id, display_name, email, role, status, created_at, created_by) "
                     "VALUES (?,?,?,?,?,?,?)", (person, name.strip() or person, email, role, "invited",
                                                self.clock(), by))
        code = self._new_code("invite", person, by, INVITE_TTL)
        self.audit(by, "account.invite", person, detail=f"role={role}")
        self._sync(person)
        return code

    def set_role(self, by: str, by_perms: set[str], person: str, role: str) -> None:
        self._need_manage(by, by_perms, person)
        self._check_role(by_perms, role)
        self.store.x("UPDATE accounts SET role=? WHERE id=?", (role, person))
        self.audit(by, "account.role", person, detail=role)
        self._sync(person)

    def set_access(self, by: str, by_perms: set[str], person: str, grants: list[str], denies: list[str]) -> None:
        self._need_manage(by, by_perms, person)
        bad = [p for p in grants + denies if p not in PERMISSIONS]
        if bad:
            raise AuthError(f"Unknown permission: {', '.join(bad)}")
        if "decisions.founder" in grants:
            raise AuthError("Founder decisions are never given from the dashboard.", 403)
        if not set(grants) <= by_perms:
            raise AuthError("You can only give access you have yourself.", 403)
        a = self.get(person)
        if a["role"] == ROLE_CHAT:
            raise AuthError("Pick a role first; this account's access is managed in chat until then.")
        self.store.x("UPDATE accounts SET grants=?, denies=? WHERE id=?",
                     (Store.dumps(sorted(set(grants))), Store.dumps(sorted(set(denies))), person))
        self.audit(by, "account.access", person, detail=f"+{sorted(grants)} -{sorted(denies)}")
        self._sync(person)

    def set_status(self, by: str, by_perms: set[str], person: str, active: bool) -> None:
        self._need_manage(by, by_perms, person)
        if person == by:
            raise AuthError("You can't disable your own account.")
        self.store.x("UPDATE accounts SET status=? WHERE id=?", ("active" if active else "disabled", person))
        if not active:
            self._revoke_everything(person)
        self.audit(by, "account.enable" if active else "account.disable", person)
        self._sync(person)

    def unlock(self, by: str, by_perms: set[str], person: str) -> None:
        self._need_manage(by, by_perms, person)
        self.store.x("UPDATE accounts SET failed=0, locked_until=0, face_failed=0 WHERE id=?", (person,))
        self.audit(by, "account.unlock", person)

    def delete_account(self, by: str, by_perms: set[str], person: str) -> None:
        self._need_manage(by, by_perms, person)
        if person == by:
            raise AuthError("You can't delete your own account.")
        for table in ("sessions", "passkeys", "faces", "devices", "codes"):
            self.store.x(f"DELETE FROM {table} WHERE account_id=?", (person,))  # noqa: S608 (fixed table names)
        self.store.x("DELETE FROM accounts WHERE id=?", (person,))
        self.audit(by, "account.delete", person, detail="sessions, passkeys, face template and devices removed")
        self._sync(person)

    def _need_manage(self, by: str, by_perms: set[str], person: str) -> None:
        if "people.manage" not in by_perms:
            raise AuthError("You need 'manage people' for that.", 403)
        a = self.get(person)
        if a is None:
            raise AuthError("No such account.", 404)
        if a["role"] == "founder" and by != person:
            raise AuthError("The founder's account can only be changed by the founder.", 403)

    # -- passwords and lockout --------------------------------------------------------------------------------
    def _locked(self, a: dict) -> bool:
        return a["locked_until"] > self.clock()

    def _fail(self, a: dict, ip: str, method: str) -> None:
        failed = a["failed"] + 1
        if failed >= LOCK_AFTER:
            span = min(LOCK_MAX, LOCK_BASE * 2 ** a["lockouts"])
            self.store.x("UPDATE accounts SET failed=0, locked_until=?, lockouts=lockouts+1 WHERE id=?",
                         (self.clock() + span, a["id"]))
            self.audit(a["id"], "auth.locked", a["id"], "locked",
                       f"{LOCK_AFTER} misses ({method}); {span // 60} min", ip)
        else:
            self.store.x("UPDATE accounts SET failed=? WHERE id=?", (failed, a["id"]))

    def login_password(self, person: str, password: str, ip: str = "", agent: str = "") -> str:
        self.throttle(f"ip:{ip}")
        person = person.strip().lower()
        a = self.get(person)
        if a is not None and self._locked(a):
            verify_password(password, None)
            self.audit(person, "auth.password", person, "locked", ip=ip)
            raise AuthError("This account is locked for a while after too many misses. "
                            "Use a passkey, a recovery code, or ask a manager to unlock it.", 423)
        ok = verify_password(password, a["password_hash"] if a else None)
        if not ok or a is None or a["status"] != "active":
            if a is not None:
                self._fail(a, ip, "password")
            self.audit(person or "?", "auth.password", person or "?", "failed", ip=ip)
            raise AuthError("That account name and password don't match.", 401)
        self.store.x("UPDATE accounts SET failed=0, lockouts=0 WHERE id=?", (person,))
        return self.new_session(person, "password", ip=ip, agent=agent)

    def change_password(self, sid: str, new: str, ip: str = "") -> None:
        s = self.require_strong(sid)
        check_password_strength(new, s["account_id"])
        self.store.x("UPDATE accounts SET password_hash=? WHERE id=?", (hash_password(new), s["account_id"]))
        self.logout_all(s["account_id"], keep=sid)
        self.audit(s["account_id"], "account.password", s["account_id"], detail="other sessions signed out", ip=ip)

    # -- sessions -------------------------------------------------------------------------------------------
    def new_session(self, person: str, method: str, ip: str = "", agent: str = "") -> str:
        sid = secrets.token_urlsafe(32)
        now = self.clock()
        strong = now if method in STRONG_METHODS else 0
        self.store.x("INSERT INTO sessions(sid_hash, account_id, method, created_at, expires_at, last_seen, strong_at,"
                     " ip, agent) VALUES (?,?,?,?,?,?,?,?,?)",
                     (token_hash(sid), person, method, now, now + SESSION_TTL, now, strong, ip, agent[:200]))
        self.audit(person, "auth.signin", person, detail=method, ip=ip)
        return sid

    def session(self, sid: str | None) -> dict | None:
        if not sid:
            return None
        s = self.store.one("SELECT s.*, a.status FROM sessions s JOIN accounts a ON a.id = s.account_id "
                           "WHERE s.sid_hash=?", (token_hash(sid),))
        now = self.clock()
        if s is None or s["revoked"] or s["expires_at"] < now or s["status"] != "active":
            return None
        if now - s["last_seen"] > 60:
            self.store.x("UPDATE sessions SET last_seen=? WHERE sid_hash=?", (now, s["sid_hash"]))
        return s

    def is_strong(self, s: dict) -> bool:
        return self.clock() - s["strong_at"] <= STRONG_WINDOW

    def require_strong(self, sid: str) -> dict:
        s = self.session(sid)
        if s is None:
            raise AuthError("Sign in first.", 401)
        if not self.is_strong(s):
            raise AuthError("Confirm it's you with your passkey or password first.", 428)
        return s

    def mark_strong(self, sid: str) -> None:
        self.store.x("UPDATE sessions SET strong_at=? WHERE sid_hash=?", (self.clock(), token_hash(sid)))

    def logout(self, sid: str) -> None:
        s = self.session(sid)
        self.store.x("UPDATE sessions SET revoked=1 WHERE sid_hash=?", (token_hash(sid),))
        if s:
            self.audit(s["account_id"], "auth.signout", s["account_id"])

    def logout_all(self, person: str, keep: str | None = None) -> int:
        keep_h = token_hash(keep) if keep else ""
        n = self.store.x("UPDATE sessions SET revoked=1 WHERE account_id=? AND sid_hash<>? AND revoked=0",
                         (person, keep_h))
        self.audit(person, "auth.signout_all", person, detail=f"{n} sessions")
        return n

    def list_sessions(self, person: str, current: str | None = None) -> list[dict]:
        cur = token_hash(current) if current else ""
        rows = self.store.q("SELECT * FROM sessions WHERE account_id=? AND revoked=0 AND expires_at>? "
                            "ORDER BY last_seen DESC", (person, self.clock()))
        return [{"id": r["sid_hash"][:16], "method": r["method"], "created_at": r["created_at"],
                 "last_seen": r["last_seen"], "ip": r["ip"], "agent": r["agent"], "current": r["sid_hash"] == cur}
                for r in rows]

    def revoke_session(self, person: str, short_id: str) -> bool:
        if len(short_id) != 16:
            return False
        n = self.store.x("UPDATE sessions SET revoked=1 WHERE account_id=? AND substr(sid_hash,1,16)=?",
                         (person, short_id))
        self.audit(person, "auth.session_revoke", person, detail=short_id)
        return n > 0

    def _revoke_everything(self, person: str) -> None:
        self.store.x("UPDATE sessions SET revoked=1 WHERE account_id=?", (person,))
        self.store.x("UPDATE devices SET revoked=1 WHERE account_id=?", (person,))

    # -- trusted devices (the second factor for face sign-in) -----------------------------------------------
    def trust_device(self, sid: str, label: str = "") -> str:
        s = self.require_strong(sid)
        token = secrets.token_urlsafe(32)
        self.store.x("INSERT INTO devices(token_hash, account_id, label, created_at) VALUES (?,?,?,?)",
                     (token_hash(token), s["account_id"], label[:80], self.clock()))
        self.audit(s["account_id"], "device.trust", s["account_id"], detail=label[:80])
        return token

    def device_account(self, token: str | None) -> str | None:
        if not token:
            return None
        d = self.store.one("SELECT * FROM devices WHERE token_hash=? AND revoked=0", (token_hash(token),))
        return d["account_id"] if d else None

    def touch_device(self, token: str) -> None:
        self.store.x("UPDATE devices SET last_used=? WHERE token_hash=?", (self.clock(), token_hash(token)))

    def list_devices(self, person: str) -> list[dict]:
        return [{"id": r["token_hash"][:16], "label": r["label"], "created_at": r["created_at"],
                 "last_used": r["last_used"]}
                for r in self.store.q("SELECT * FROM devices WHERE account_id=? AND revoked=0", (person,))]

    def forget_device(self, person: str, short_id: str) -> bool:
        n = self.store.x("UPDATE devices SET revoked=1 WHERE account_id=? AND substr(token_hash,1,16)=?",
                         (person, short_id))
        self.audit(person, "device.forget", person, detail=short_id)
        return n > 0

    # -- one-time codes: invites, resets, recovery --------------------------------------------------------------
    def _new_code(self, kind: str, person: str, by: str, ttl: int | None) -> str:
        code = secrets.token_urlsafe(24) if kind != "recovery" else _code()
        exp = self.clock() + ttl if ttl else None
        self.store.x("INSERT INTO codes(code_hash, kind, account_id, created_by, created_at, expires_at) "
                     "VALUES (?,?,?,?,?,?)", (token_hash(code), kind, person, by, self.clock(), exp))
        return code

    def _take_code(self, kind: str, code: str, person: str | None = None) -> dict | None:
        c = self.store.one("SELECT * FROM codes WHERE code_hash=? AND kind=?", (token_hash(code.strip().upper()
                                                                                         if kind == "recovery"
                                                                                         else code.strip()), kind))
        if c is None or c["used_at"] or (c["expires_at"] and c["expires_at"] < self.clock()):
            return None
        if person is not None and c["account_id"] != person:
            return None
        self.store.x("UPDATE codes SET used_at=? WHERE code_hash=?", (self.clock(), c["code_hash"]))
        return c

    def invite_info(self, code: str) -> dict | None:
        c = self.store.one("SELECT * FROM codes WHERE code_hash=? AND kind IN ('invite','reset')",
                           (token_hash(code.strip()),))
        if c is None or c["used_at"] or (c["expires_at"] and c["expires_at"] < self.clock()):
            return None
        a = self.get(c["account_id"])
        return {"kind": c["kind"], "account": a["id"], "name": a["display_name"], "role": a["role"]} if a else None

    def accept_invite(self, code: str, password: str, ip: str = "", agent: str = "") -> tuple[str, list[str]]:
        """Invite or reset link: set the password, get a session and fresh recovery codes."""
        self.throttle(f"ip:{ip}")
        info = self.invite_info(code)
        if info is None:
            raise AuthError("This link has expired or was already used. Ask for a new one.", 410)
        check_password_strength(password, info["account"])
        c = self._take_code(info["kind"], code)
        person = c["account_id"]
        self.store.x("UPDATE accounts SET password_hash=?, status='active', failed=0, locked_until=0 WHERE id=?",
                     (hash_password(password), person))
        if info["kind"] == "reset":
            self._revoke_everything(person)
        self.audit(person, f"account.{info['kind']}_accepted", person, ip=ip)
        sid = self.new_session(person, "setup", ip=ip, agent=agent)
        return sid, self.new_recovery_codes(person)

    def reset_link(self, by: str, by_perms: set[str], person: str) -> str:
        self._need_manage(by, by_perms, person)
        code = self._new_code("reset", person, by, RESET_TTL)
        self.audit(by, "account.reset_issued", person)
        return code

    def new_recovery_codes(self, person: str) -> list[str]:
        self.store.x("DELETE FROM codes WHERE account_id=? AND kind='recovery'", (person,))
        codes = [self._new_code("recovery", person, person, None) for _ in range(10)]
        self.audit(person, "account.recovery_codes", person, detail="10 new codes; old ones void")
        return codes

    def recovery_left(self, person: str) -> int:
        return self.store.one("SELECT COUNT(*) AS n FROM codes WHERE account_id=? AND kind='recovery' AND used_at "
                              "IS NULL", (person,))["n"]

    def recover(self, person: str, code: str, new_password: str, ip: str = "", agent: str = "") -> str:
        self.throttle(f"ip:{ip}")
        person = person.strip().lower()
        a = self.get(person)
        if a is None or a["status"] == "disabled" or self._take_code("recovery", code, person) is None:
            if a is not None:
                self._fail(a, ip, "recovery")
            self.audit(person or "?", "auth.recovery", person or "?", "failed", ip=ip)
            raise AuthError("That recovery code doesn't work for this account.", 401)
        check_password_strength(new_password, person)
        self.store.x("UPDATE accounts SET password_hash=?, failed=0, locked_until=0, face_failed=0 WHERE id=?",
                     (hash_password(new_password), person))
        self._revoke_everything(person)
        self.audit(person, "auth.recovery", person, detail=f"{self.recovery_left(person)} codes left", ip=ip)
        return self.new_session(person, "recovery", ip=ip, agent=agent)


__all__ = ["Identity", "AuthError", "WeakPassword", "ROLES", "ROLE_CHAT", "SESSION_TTL"]
