"""Server console tools for accounts. Run on the server itself (they need the identity database).

  python -m app.identity.admin founder <account> "<Name>"   one-time link (24 h) to set the founder's password
  python -m app.identity.admin unlock <account>             clear a lockout
  python -m app.identity.admin audit [n]                    the last n sign-in and account events
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from app.identity.service import Identity
from app.identity.store import Store


def _identity() -> Identity:
    path = os.environ.get("IDENTITY_DB_PATH") or (str(Path(os.environ["AOS_DB_PATH"]).with_name("identity.sqlite"))
                                                   if os.environ.get("AOS_DB_PATH") else None)
    if not path:
        sys.exit("Set IDENTITY_DB_PATH or AOS_DB_PATH first.")
    return Identity(Store(path))


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    idn = _identity()
    if argv[0] == "founder" and len(argv) >= 3:
        code = idn.founder_setup(argv[1].strip().lower(), argv[2])
        base = os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
        print(f"Open this once within 24 hours: {base}/login?invite={code}")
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
