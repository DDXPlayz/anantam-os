"""Passkeys (WebAuthn, py_webauthn). Phones use Face ID or the fingerprint sensor; Macs and iPads Touch ID or
Face ID; Windows Hello on PCs; or a phone's passkey over the QR hand-off. The private key never leaves the
person's device; the server keeps only the public key and a signature counter.

Sign-in is "usernameless": the browser offers the passkeys it holds for this site, and the credential's
user handle names the account. User verification (the biometric or device PIN) is required.
"""
from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

from app.identity.service import AuthError, Identity

CHALLENGE_TTL = 120


@dataclass
class Passkeys:
    identity: Identity
    rp_name: str = "Anantam OS"
    # token -> (kind, challenge, account, expiry)
    _pending: dict[str, tuple[str, bytes, str | None, float]] = field(default_factory=dict)

    @staticmethod
    def rp_for(origin: str) -> str:
        return urlparse(origin).hostname or "localhost"

    def _remember(self, kind: str, challenge: bytes, account: str | None) -> str:
        now = time.time()
        for k in [k for k, v in self._pending.items() if v[3] < now]:
            self._pending.pop(k, None)
        token = secrets.token_urlsafe(16)
        self._pending[token] = (kind, challenge, account, now + CHALLENGE_TTL)
        return token

    def _take(self, token: str, kind: str) -> tuple[bytes, str | None]:
        item = self._pending.pop(token, None)
        if item is None or item[0] != kind or item[3] < time.time():
            raise AuthError("That passkey request expired. Try again.", 410)
        return item[1], item[2]

    # -- registration (signed-in, recent strong sign-in or first setup) -------------------------------------
    def begin_register(self, account: str, origin: str) -> dict:
        a = self.identity.get(account)
        existing = self.identity.store.q("SELECT cred_id FROM passkeys WHERE account_id=?", (account,))
        opts = generate_registration_options(
            rp_id=self.rp_for(origin), rp_name=self.rp_name, user_name=account,
            user_id=account.encode(), user_display_name=a["display_name"] if a else account,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["cred_id"]))
                                 for r in existing])
        token = self._remember("register", opts.challenge, account)
        return {"token": token, "options": json.loads(options_to_json(opts))}

    def finish_register(self, account: str, token: str, credential: dict, origin: str, nickname: str = "") -> dict:
        challenge, expected = self._take(token, "register")
        if expected != account:
            raise AuthError("That passkey request belongs to another sign-in.", 403)
        try:
            v = verify_registration_response(credential=credential, expected_challenge=challenge,
                                             expected_rp_id=self.rp_for(origin), expected_origin=origin,
                                             require_user_verification=True)
        except Exception as exc:          # the library raises several types; all mean "not accepted"
            self.identity.audit(account, "passkey.add", account, "failed", str(exc)[:200])
            raise AuthError("The passkey wasn't accepted. Try again.", 400) from None
        cred_id = bytes_to_base64url(v.credential_id)
        transports = credential.get("response", {}).get("transports") or []
        self.identity.store.x("INSERT INTO passkeys(cred_id, account_id, public_key, sign_count, transports, nickname,"
                              " created_at) VALUES (?,?,?,?,?,?,?)",
                              (cred_id, account, v.credential_public_key, v.sign_count, json.dumps(transports),
                               (nickname or "Passkey")[:60], time.time()))
        self.identity.audit(account, "passkey.add", account, detail=(nickname or "Passkey")[:60])
        return {"id": cred_id[:16], "nickname": nickname or "Passkey"}

    # -- sign-in ----------------------------------------------------------------------------------------------
    def begin_login(self, origin: str) -> dict:
        opts = generate_authentication_options(rp_id=self.rp_for(origin),
                                               user_verification=UserVerificationRequirement.REQUIRED)
        token = self._remember("login", opts.challenge, None)
        return {"token": token, "options": json.loads(options_to_json(opts))}

    def finish_login(self, token: str, credential: dict, origin: str, ip: str = "") -> tuple[str, str]:
        """Checks the assertion; returns (account, credential id). The caller opens the session."""
        self.identity.throttle(f"ip:{ip}")
        challenge, _ = self._take(token, "login")
        row = self.identity.store.one("SELECT * FROM passkeys WHERE cred_id=?", (str(credential.get("id", "")),))
        if row is None:
            self.identity.audit("?", "auth.passkey", "?", "failed", "unknown passkey", ip)
            raise AuthError("This passkey isn't registered here.", 401)
        handle = credential.get("response", {}).get("userHandle")
        if handle and base64url_to_bytes(handle).decode(errors="replace") != row["account_id"]:
            raise AuthError("This passkey isn't registered here.", 401)
        try:
            v = verify_authentication_response(credential=credential, expected_challenge=challenge,
                                               expected_rp_id=self.rp_for(origin), expected_origin=origin,
                                               credential_public_key=row["public_key"],
                                               credential_current_sign_count=row["sign_count"],
                                               require_user_verification=True)
        except Exception as exc:
            self.identity.audit(row["account_id"], "auth.passkey", row["account_id"], "failed", str(exc)[:200], ip)
            raise AuthError("The passkey check failed. Try again.", 401) from None
        a = self.identity.get(row["account_id"])
        if a is None or a["status"] != "active":
            raise AuthError("This account is not active.", 403)
        self.identity.store.x("UPDATE passkeys SET sign_count=?, last_used=? WHERE cred_id=?",
                              (v.new_sign_count, time.time(), row["cred_id"]))
        # A passkey proves the person: clear password lockout too.
        self.identity.store.x("UPDATE accounts SET failed=0, locked_until=0, face_failed=0 WHERE id=?", (a["id"],))
        return a["id"], row["cred_id"]

    # -- management -------------------------------------------------------------------------------------------
    def list(self, account: str) -> list[dict]:
        return [{"id": r["cred_id"][:16], "nickname": r["nickname"], "created_at": r["created_at"],
                 "last_used": r["last_used"], "transports": json.loads(r["transports"] or "[]")}
                for r in self.identity.store.q("SELECT * FROM passkeys WHERE account_id=? ORDER BY created_at",
                                               (account,))]

    def remove(self, account: str, short_id: str) -> bool:
        n = self.identity.store.x("DELETE FROM passkeys WHERE account_id=? AND substr(cred_id,1,16)=?",
                                  (account, short_id))
        self.identity.audit(account, "passkey.remove", account, detail=short_id)
        return n > 0
