"""Reads the secret file (KEY=value lines) into the environment at start-up.

Location: AOS_ENV_FILE, else ./.env (never committed: it is in .gitignore). Values already in the
environment win. Nothing here is ever printed or logged.
"""
from __future__ import annotations

import os
from pathlib import Path


def load_env_file(path: str | None = None, environ: dict | None = None) -> int:
    environ = os.environ if environ is None else environ
    p = Path(path or environ.get("AOS_ENV_FILE") or ".env")
    if not p.is_file():
        return 0
    n = 0
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in environ:
            environ[key] = value
            n += 1
    return n
