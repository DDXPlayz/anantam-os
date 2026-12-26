r"""Start the server: reads the secret file first, then runs uvicorn.

    .venv\Scripts\python -m app.run            (PC: Telegram polling, data in data\aos.db)
"""
from __future__ import annotations

import os

from app.envfile import load_env_file
from app.process_lock import AlreadyRunning, acquire, lock_path


def main() -> None:
    load_env_file()
    os.environ.setdefault("AOS_DB_PATH", os.path.join("data", "aos.db"))
    os.environ.setdefault("CLAUDE_LANE_WORKER", "auto")    # departments do lane jobs in the server (lane_worker.py)
    os.makedirs(os.path.dirname(os.environ["AOS_DB_PATH"]) or ".", exist_ok=True)
    try:                                    # one server per database: never two copies polling and sending
        held = acquire(lock_path(os.environ["AOS_DB_PATH"]))
    except AlreadyRunning as exc:
        raise SystemExit(str(exc)) from None
    import uvicorn

    host = os.environ.get("AOS_HOST", "127.0.0.1")
    port = int(os.environ.get("AOS_PORT", "8000"))
    try:
        uvicorn.run("app.api.main:app", host=host, port=port, proxy_headers=True, forwarded_allow_ips="127.0.0.1")
    finally:
        held.close()


if __name__ == "__main__":
    main()
