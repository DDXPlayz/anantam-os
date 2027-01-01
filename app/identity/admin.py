"""Server console tools for accounts. Run on the server itself (they need the identity database).

Reads the same secret file as the server: AOS_ENV_FILE, else /etc/anantam/aos.env, else ./.env (on the PC). On the
server run it as the service user: sudo -u aos /opt/anantam/.venv/bin/python -m app.identity.admin ...

  python -m app.identity.admin founder <account> "<Name>"   one-time link (24 h) to set the founder's password
  python -m app.identity.admin unlock <account>             clear a lockout
  python -m app.identity.admin audit [n]                    the last n sign-in and account events
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from app.envfile import SERVER_ENV_FILE, load_server_env
from app.identity.service import AuthError, Identity
from app.identity.store import Store

LOCAL_DB = os.path.join("data", "aos.db")          # app.run's default on the PC


def _load_settings(environ: dict, server_file: str | None = None) -> None:
    """The same secret file the server reads (systemd's EnvironmentFile is not read by a console command)."""
    server_file = server_file or SERVER_ENV_FILE
    try:
        load_server_env(environ, server_file)
    except PermissionError:
        sys.exit(f"Can't read {server_file}. Run as the service user: "
                 "sudo -u aos /opt/anantam/.venv/bin/python -m app.identity.admin ...")
    if not environ.get("AOS_DB_PATH") and not environ.get("IDENTITY_DB_PATH") and os.path.isfile(LOCAL_DB):
        environ["AOS_DB_PATH"] = LOCAL_DB


def identity_path(environ: dict) -> str | None:
    """Where the server keeps accounts (app/api/identity.py): IDENTITY_DB_PATH, else next to AOS_DB_PATH."""
    if environ.get("IDENTITY_DB_PATH"):
        return environ["IDENTITY_DB_PATH"]
    if environ.get("AOS_DB_PATH"):
        return str(Path(environ["AOS_DB_PATH"]).with_name("identity.sqlite"))
    return None


def _identity() -> Identity:
    path = identity_path(os.environ)
    if not path:
        sys.exit(f"No AOS_DB_PATH found in AOS_ENV_FILE, {SERVER_ENV_FILE} or ./.env. "
                 "Set IDENTITY_DB_PATH or AOS_DB_PATH first.")
    return Identity(Store(path))


def invite_link(environ: dict, code: str) -> str:
    base = (environ.get("PUBLIC_BASE_URL") or "http://localhost:8000").rstrip("/")
    return f"{base}/login?invite={code}"


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    _load_settings(os.environ)
    idn = _identity()
    if argv[0] == "founder" and len(argv) >= 3:
        try:
            code = idn.founder_setup(argv[1].strip().lower(), argv[2])
        except AuthError as exc:
            sys.exit(str(exc))
        if not os.environ.get("PUBLIC_BASE_URL"):
            print("PUBLIC_BASE_URL is not set: the link below only works on this machine.")
        print(f"Open this once within 24 hours: {invite_link(os.environ, code)}")
    elif argv[0] == "unlock" and len(argv) == 2:
        idn.store.x("UPDATE accounts SET failed=0, locked_until=0, face_failed=0 WHERE id=?", (argv[1],))
        idn.audit("console", "account.unlock", argv[1])
        print("unlocked")
    elif argv[0] == "audit":
        for r in reversed(idn.audit_log(int(argv[1]) if len(argv) > 1 else 50)):
            when = datetime.fromtimestamp(r["at"]).strftime("%d %b %H:%M")
            print(f"{when}  {r['actor']:<12} {r['action']:<24} {r['target']:<12} {r['result']:<8} {r['detail'] or ''}")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
