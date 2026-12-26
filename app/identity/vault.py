"""Password hashing and sealing of biometric templates. Standard library + `cryptography` only.

Passwords: scrypt (n=2**15, r=8, p=1), random 16-byte salt, constant-time compare.
Face templates: AES-256-GCM. The key comes from IDENTITY_KEY (32 random bytes, base64) in the server's
secret file; without it a key is derived from DASHBOARD_SECRET with HKDF under its own label, so the two
never share key material. Each template is bound to its account id (associated data), so a sealed blob
copied onto another account does not open.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets as _secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
MIN_PASSWORD = 12


class WeakPassword(ValueError):
    pass


def check_password_strength(pw: str, account_id: str = "") -> None:
    if len(pw) < MIN_PASSWORD:
        raise WeakPassword(f"Use at least {MIN_PASSWORD} characters (a short sentence works well).")
    if len(set(pw)) < 5:
        raise WeakPassword("That password repeats too few characters.")
    if account_id and account_id.lower() in pw.lower():
        raise WeakPassword("Don't put your account name in the password.")


def hash_password(pw: str) -> str:
    salt = _secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=64 * 1024 * 1024)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        # Burn similar time so a missing account or password does not answer faster.
        hashlib.scrypt(pw.encode(), salt=b"0" * 16, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=64 * 1024 * 1024)
        return False
    _, n, r, p, salt, dk = stored.split("$")
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                         maxmem=64 * 1024 * 1024)
    return hmac.compare_digest(got.hex(), dk)


def token_hash(token: str) -> str:
    """Stored form of session ids, device tokens, invite and recovery codes: a leaked table holds no live token."""
    return hashlib.sha256(token.encode()).hexdigest()


def template_key(env: dict | None = None) -> bytes | None:
    env = os.environ if env is None else env
    raw = env.get("IDENTITY_KEY")
    if raw:
        key = base64.b64decode(raw)
        if len(key) != 32:
            raise ValueError("IDENTITY_KEY must be 32 random bytes, base64-encoded")
        return key
    base = env.get("DASHBOARD_SECRET")
    if not base:
        return None
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"anantam-os", info=b"face-template-v1")
    return hkdf.derive(base.encode())


class Sealer:
    def __init__(self, key: bytes | None):
        self._aead = AESGCM(key) if key else None

    @property
    def ready(self) -> bool:
        return self._aead is not None

    def seal(self, data: bytes, bound_to: str) -> bytes:
        if self._aead is None:
            raise RuntimeError("no IDENTITY_KEY or DASHBOARD_SECRET: biometric templates cannot be stored")
        nonce = _secrets.token_bytes(12)
        return b"v1" + nonce + self._aead.encrypt(nonce, data, bound_to.encode())

    def open(self, blob: bytes, bound_to: str) -> bytes:
        if self._aead is None or not blob.startswith(b"v1"):
            raise RuntimeError("cannot open template")
        return self._aead.decrypt(blob[2:14], blob[14:], bound_to.encode())
