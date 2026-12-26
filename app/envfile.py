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


SERVER_ENV_FILE = "/etc/anantam/aos.env"        # the systemd EnvironmentFile (infra/aos.service)


def load_server_env(environ: dict | None = None, server_file: str = SERVER_ENV_FILE) -> int:
    """For console tools run beside the server: read the secret file the running server uses.

    AOS_ENV_FILE when set; else the server's file (/etc/anantam/aos.env) when it exists; else ./.env, as app.run
    reads on the PC. One file only, so a checkout's .env never mixes with the server's settings. Raises
    PermissionError when the server's file exists but this user can't read it (run as the service user).
    """
    environ = os.environ if environ is None else environ
    if environ.get("AOS_ENV_FILE"):
        return load_env_file(environ=environ)
    p = Path(server_file)
    if p.is_file():
        if not os.access(p, os.R_OK):
            raise PermissionError(f"{p} is not readable by this user")
        return load_env_file(str(p), environ)
    return load_env_file(environ=environ)
