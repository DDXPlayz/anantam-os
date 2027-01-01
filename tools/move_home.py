r"""Move Arthur's data to another computer (Windows, Mac or the server), whole and only once (ADR-0030).

    python -m tools.move_home pack arthur-data.zip       on the old computer, with Arthur stopped
    python -m tools.move_home unpack arthur-data.zip     on the new one, with Arthur stopped
    python -m tools.move_home stay                       changed your mind: this computer keeps running Arthur

The file holds the main database, the accounts (sign-ins, passkeys, face templates), the photo library, the media and
the rest of the data folder. It is not encrypted and it holds participants' photos: carry it on your own drive or over
your own network, and delete it when the new computer works. The secret file (.env) is never packed: copy it yourself.

After `pack`, Arthur refuses to start on the old computer, so two copies never answer the team or drift apart. The old
data stays where it is. `unpack` never overwrites: what was on the new computer is kept beside it.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from app.envfile import load_server_env
from app.process_lock import AlreadyRunning, acquire, lock_path, moved_path

FORMAT = 1
SKIP_NAMES = {"moved-away.txt", "backups", ".cache", ".config", "trial"}
SKIP_ENDS = (".lock", ".db", ".db-wal", ".db-shm", ".db-journal", ".sqlite", ".sqlite-wal", ".sqlite-shm",
             ".sqlite-journal", ".tmp", ".part")
WINDOWS_PATH = re.compile(r"[A-Za-z]:[\\/]")


class Problem(RuntimeError):
    """Said to the person as it is."""


def places(env: dict[str, str]) -> dict[str, dict[str, Path]]:
    """Where this computer keeps everything: the same settings the server reads (see infra/backup.sh)."""
    main = Path(env.get("AOS_DB_PATH") or os.path.join("data", "aos.db")).resolve()
    data = main.parent
    photos = Path(env.get("PHOTO_LIBRARY_DIR") or data / "photos").resolve()
    media = Path(env.get("AOS_MEDIA_DIR") or data / "media").resolve()
    accounts = Path(env.get("IDENTITY_DB_PATH") or data / "identity.sqlite").resolve()
    return {"db": {"aos.db": main, "identity.sqlite": accounts,
                   "library.db": photos / ".studio" / "library.db"},
            "tree": {"data": data, "photos": photos, "media": media}}


def _copy_db(src: Path, dst: Path) -> None:
    a, b = sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True, timeout=30), sqlite3.connect(dst)
    try:
        with b:
            a.backup(b)
        b.execute("PRAGMA journal_mode=DELETE")          # one file, nothing beside it
        _check_db(b, src.name)
    finally:
        a.close()
        b.close()


def _check_db(db: sqlite3.Connection, name: str) -> None:
    said = db.execute("PRAGMA quick_check").fetchone()[0]
    if said != "ok":
        raise Problem(f"{name} is damaged ({said}). Restore a backup first.")


def _files(root: Path, leave: list[Path]):
    """Every file under root to carry, skipping links, databases, locks, and folders that go on their own."""
    for folder, dirs, names in os.walk(root):
        here = Path(folder)
        dirs[:] = [d for d in dirs if here / d not in leave and not (here / d).is_symlink()
                   and not (here == root and d in SKIP_NAMES)]
        for n in names:
            f = here / n
            if not f.is_symlink() and not n.lower().endswith(SKIP_ENDS) and not (here == root and n in SKIP_NAMES):
                yield f


@contextlib.contextmanager
def _stopped(main: Path):
    try:
        held = acquire(lock_path(main))
    except AlreadyRunning:
        raise Problem("Arthur is running here. Quit it first (tray or menu bar > Quit Arthur), then run this again."
                      ) from None
    try:
        yield
    finally:
        held.close()


def pack(out: Path, env: dict[str, str], *, say=print) -> dict:
    at = places(env)
    main = at["db"]["aos.db"]
    if not main.is_file():
        raise Problem(f"There is no Arthur data here ({main}).")
    out = out.resolve()
    if out.exists():
        raise Problem(f"{out} exists already. Choose another name.")
    if moved_path(main).exists():
        raise Problem("This computer's data was packed before. If you mean this copy, run `stay` first.")
    trees = at["tree"]
    count, part = 0, out.with_name(out.name + ".part")
    with _stopped(main), tempfile.TemporaryDirectory(prefix="arthur-pack-", dir=out.parent) as tmp:
        try:
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as fh, \
                    zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                dbs = [name for name, path in at["db"].items() if path.is_file()]
                for name in dbs:
                    copy = Path(tmp) / name
                    _copy_db(at["db"][name], copy)
                    z.write(copy, f"db/{name}")
                    copy.unlink()
                for name, root in trees.items():
                    inner = [p for n, p in trees.items() if n != name] + [out, part]
                    for f in _files(root, inner) if root.is_dir() else ():
                        if f in (out, part):
                            continue
                        z.write(f, f"files/{name}/{f.relative_to(root).as_posix()}")
                        count += 1
                manifest = {"format": FORMAT, "made": datetime.now().astimezone().isoformat(timespec="seconds"),
                            "db": dbs, "files": count}
                z.writestr("MANIFEST.json", json.dumps(manifest, indent=2))
            part.replace(out)
        finally:
            part.unlink(missing_ok=True)
        moved_path(main).write_text(
            f"Arthur's data was packed for another computer on {manifest['made'][:10]}, so Arthur doesn't start here. "
            "Connect this computer to the new one from Arthur's menu, or run `python -m tools.move_home stay` to keep "
            "running Arthur here.\n", encoding="utf-8")
    say(f"Packed {len(dbs)} databases and {count} files into {out} ({out.stat().st_size / 1e6:.1f} MB).")
    say("Arthur won't start on this computer now; its data is still here.")
    say("Next: copy this file and your .env to the new computer, run unpack there, then delete the file.")
    return manifest


def _safe(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    bad = p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name or not p.parts
    if bad:
        raise Problem(f"This isn't a file `pack` made (odd name inside: {name[:80]!r}).")
    return p


def _manifest(z: zipfile.ZipFile) -> dict:
    try:
        m = json.loads(z.read("MANIFEST.json"))
        ok = m["format"] == FORMAT and "aos.db" in m["db"]
    except (KeyError, ValueError, TypeError):
        ok, m = False, {}
    if not ok:
        raise Problem("This isn't a file `pack` made, or a newer Arthur made it. Update Arthur here first.")
    return m


def unpack(src: Path, env: dict[str, str], *, say=print) -> dict:
    at = places(env)
    main = at["db"]["aos.db"]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    main.parent.mkdir(parents=True, exist_ok=True)
    with _stopped(main), zipfile.ZipFile(src) as z:
        manifest = _manifest(z)
        members = [(i, _safe(i.filename)) for i in z.infolist() if not i.is_dir() and i.filename != "MANIFEST.json"]
        plan: list[tuple[zipfile.ZipInfo, str, PurePosixPath]] = []
        for info, p in members:
            known = (len(p.parts) == 2 and p.parts[0] == "db" and p.parts[1] in at["db"]) or \
                    (len(p.parts) > 2 and p.parts[0] == "files" and p.parts[1] in at["tree"])
            if not known:
                raise Problem(f"This isn't a file `pack` made (it holds {info.filename[:80]!r}).")
            plan.append((info, p.parts[1], PurePosixPath(*p.parts[2:])))
        need = sum(i.file_size for i, _, _ in plan)
        if shutil.disk_usage(main.parent).free < need * 1.05:
            raise Problem(f"Not enough room: {need / 1e9:.1f} GB needed.")

        # Everything is unpacked and checked beside its place first; only then does anything here change.
        fresh = {name: root.with_name(f"{root.name}.new-{stamp}") for name, root in at["tree"].items()}
        dbs = fresh["data"] / ".db"
        try:
            for info, name, rest in plan:
                target = dbs / name if info.filename.startswith("db/") else fresh[name].joinpath(*rest.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as a, open(target, "wb") as b:       # reading to the end checks the CRC
                    shutil.copyfileobj(a, b, 1 << 20)
            for name in manifest["db"]:
                db = sqlite3.connect(dbs / name)
                try:
                    _check_db(db, name)
                finally:
                    db.close()
        except (zipfile.BadZipFile, sqlite3.DatabaseError, OSError) as exc:
            raise Problem(f"The file is damaged or didn't copy fully ({exc}). Nothing here changed.") from None
        except Problem:
            raise
        else:
            kept = _place(at, fresh, dbs, manifest, stamp)
        finally:
            for f in fresh.values():
                shutil.rmtree(f, ignore_errors=True)
        moved_path(main).unlink(missing_ok=True)
    say(f"Unpacked {len(manifest['db'])} databases and {manifest['files']} files into {main.parent}.")
    for k in kept:
        say(f"What was here before is kept in {k}")
    for line in advice(env):
        say(line)
    say("Start Arthur, sign in with your password, check it, then delete the packed file.")
    return manifest


def _place(at, fresh, dbs: Path, manifest: dict, stamp: str) -> list[Path]:
    """Swap the unpacked files in. Anything already in the way moves to a "before" folder next to the data."""
    main = at["db"]["aos.db"]
    before = main.parent.with_name(f"{main.parent.name}-before-{stamp}")
    kept: set[Path] = set()

    def aside(path: Path, label: str) -> None:
        if path.exists():
            dst = before / label / path.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(dst))
            kept.add(before)
    for name, path in at["db"].items():
        for end in ("", "-wal", "-shm", "-journal"):               # an old log must never be replayed on the new file
            aside(path.with_name(path.name + end), "db")
        if name in manifest["db"]:
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dbs / name), str(path))
    shutil.rmtree(dbs, ignore_errors=True)
    for name in ("photos", "media", "data"):
        root = at["tree"][name]
        for f in sorted(p for p in fresh[name].rglob("*") if p.is_file()) if fresh[name].is_dir() else ():
            target = root / f.relative_to(fresh[name])
            if target.exists():
                aside(target, str(Path(name) / f.relative_to(fresh[name]).parent))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(target))
    return sorted(kept)


def advice(env: dict[str, str], windows: bool = os.name == "nt") -> list[str]:
    """Settings that came from the other computer and can't be right here."""
    out = []
    if not env.get("DASHBOARD_SECRET"):
        out.append("No DASHBOARD_SECRET is set here: copy your .env from the old computer before you start Arthur.")
    odd = sorted(k for k, v in env.items() if k.isupper() and WINDOWS_PATH.match(v or "")) if not windows else []
    odd = [k for k in odd if k in MINE]
    if odd:
        out.append(f"These settings in .env are still Windows paths, change or empty them: {', '.join(odd)}")
    return out


MINE = {"AOS_DB_PATH", "IDENTITY_DB_PATH", "PHOTO_LIBRARY_DIR", "AOS_MEDIA_DIR", "PHOTO_INBOX_DIRS",
        "SOCIAL_PIPELINE_DIR", "TRACK_RECORD_PATH", "BRAND_FONT", "BRAND_LOGO", "CHROME", "WAKE_MODEL_PATH",
        "FACE_MODEL_DIR"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Move Arthur's data to another computer")
    sub = ap.add_subparsers(dest="do", required=True)
    for name, words in (("pack", "make the file on the old computer"), ("unpack", "put it on the new one")):
        sub.add_parser(name, help=words).add_argument("file", type=Path)
    sub.add_parser("stay", help="keep running Arthur here after a pack")
    args = ap.parse_args(argv)
    try:
        load_server_env()
        env = dict(os.environ)
        if args.do == "pack":
            pack(args.file, env)
        elif args.do == "unpack":
            if not args.file.is_file():
                raise Problem(f"There is no file at {args.file}.")
            unpack(args.file, env)
        else:
            moved_path(places(env)["db"]["aos.db"]).unlink(missing_ok=True)
            print("Arthur starts on this computer again. Make sure no other computer runs the packed copy.")
    except (Problem, PermissionError, zipfile.BadZipFile) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
