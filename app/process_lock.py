"""One Arthur server per database: a file lock next to the main database, held while the server runs.

Two servers on one machine would both poll Telegram, send every brief twice and write the same database. app.run
takes the lock before starting uvicorn; the operating system releases it when the process ends, even after a crash.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import IO


class AlreadyRunning(RuntimeError):
    pass


def lock_path(db_path: str | os.PathLike) -> Path:
    p = Path(db_path)
    return p.with_name(p.name + ".lock")


def moved_path(db_path: str | os.PathLike) -> Path:
    return Path(db_path).with_name("moved-away.txt")


def moved_away(db_path: str | os.PathLike) -> str | None:
    """What to say when tools/move_home.py packed this computer's data for another one, else None."""
    try:
        return moved_path(db_path).read_text(encoding="utf-8").strip() or "Arthur's data was moved to another computer."
    except OSError:
        return None


def _holder(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8").strip() or "pid unknown"
    except OSError:
        return "pid unknown"


def acquire(path: str | os.PathLike) -> IO[str]:
    """Take the lock or raise AlreadyRunning. Keep the returned file open for as long as the server runs."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fh = open(p, "a+", encoding="utf-8")  # noqa: SIM115 - held open on purpose: closing it releases the lock
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise AlreadyRunning(f"Another Arthur server is already running with this database ({_holder(p)}; lock "
                             f"{p}). Only one copy may run: stop the other one first.") from None
    fh.seek(0)
    fh.truncate()
    fh.write(f"pid {os.getpid()}\n")
    fh.flush()
    return fh
