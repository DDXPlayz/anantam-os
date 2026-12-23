"""The photo library: one big folder of labelled photos, and the database that knows what is in it.

  <root>/library/2026/2026-11-22 Robotics workshop/2026-11-22_1015_robotics-workshop_q82_1f3a9c.jpg
  <root>/discarded/          useless ones, with the reason, for DISCARD_DAYS; one click brings any of them back
  <root>/drop-here/          copy photos into this folder and they are picked up by themselves
  <root>/.studio/            the database, small pictures for the screen, face-blurred copies, the waiting line

The files stay useful without Arthur: folders and names say the date, the event and the score, and the labels are
written inside each JPEG (app/studio/xmp.py) plus a photos.csv in every event folder. `root` can be any disk
(PHOTO_LIBRARY_DIR). Photos of children live here: nothing in this module sends anything anywhere.
"""
from __future__ import annotations

import csv
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.studio.xmp import packet, with_xmp

DISCARD_DAYS = 30
SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
  id TEXT PRIMARY KEY, sha TEXT UNIQUE, name TEXT, kind TEXT DEFAULT 'image', path TEXT, status TEXT,
  why TEXT DEFAULT '',
  batch TEXT, event TEXT, taken TEXT, taken_from TEXT, category TEXT DEFAULT '', tags TEXT DEFAULT '[]',
  people TEXT DEFAULT '[]', caption TEXT DEFAULT '', score INTEGER DEFAULT 0, look TEXT DEFAULT '{}', phash TEXT,
  width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, faces INTEGER, boxes TEXT DEFAULT '[]', same_as TEXT,
  favourite INTEGER DEFAULT 0, touched INTEGER DEFAULT 0, used INTEGER DEFAULT 0, by TEXT, source TEXT,
  added TEXT, discarded_at TEXT);
CREATE INDEX IF NOT EXISTS photos_status ON photos(status, score);
CREATE INDEX IF NOT EXISTS photos_event ON photos(event);
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, name TEXT, day TEXT, activity TEXT, auto INTEGER DEFAULT 0, created TEXT);
CREATE TABLE IF NOT EXISTS batches (
  id TEXT PRIMARY KEY, day TEXT, event_name TEXT, event TEXT, by TEXT, source TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS faces (
  id TEXT PRIMARY KEY, photo TEXT, box TEXT, vec BLOB, person TEXT);
CREATE INDEX IF NOT EXISTS faces_photo ON faces(photo);
CREATE TABLE IF NOT EXISTS people (id TEXT PRIMARY KEY, name TEXT UNIQUE, created TEXT);
CREATE TABLE IF NOT EXISTS seen (path TEXT PRIMARY KEY, mark TEXT, sha TEXT);
CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, created TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""
JSON_FIELDS = ("tags", "people", "look", "boxes")
EDITABLE = {"event", "taken", "category", "tags", "people", "caption", "favourite", "status", "why", "score", "path",
            "look", "phash", "width", "height", "faces", "boxes", "same_as", "touched", "used", "taken_from",
            "discarded_at", "kind", "batch"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^\w]+", "-", text.lower(), flags=re.UNICODE).strip("-_")[:limit].strip("-") or "photos"


def folder_name(text: str) -> str:
    """Safe on Windows, macOS and Google Drive."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", text)
    return re.sub(r"\s+", " ", clean).strip(" .")[:80] or "Photos"


class Library:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.inner = self.root / ".studio"
        for d in (self.root / "library", self.root / "discarded", self.root / "drop-here", self.inner / "waiting",
                  self.inner / "thumb", self.inner / "work", self.inner / "safe", self.inner / "boards"):
            d.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.inner / "library.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        with self.lock, self.db:
            self.db.executescript(SCHEMA)

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def __del__(self) -> None:
        if hasattr(self, "db"):
            self.db.close()

    # -- small helpers ----------
    def rows(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, tuple(args)).fetchall()

    def one(self, sql: str, args: Iterable = ()) -> sqlite3.Row | None:
        with self.lock:
            return self.db.execute(sql, tuple(args)).fetchone()

    def run(self, sql: str, args: Iterable = ()) -> int:
        with self.lock, self.db:
            return self.db.execute(sql, tuple(args)).rowcount

    def setting(self, key: str, default=None):
        r = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value) -> None:
        self.run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value)))

    # -- photos ----------
    @staticmethod
    def _photo(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        for k in JSON_FIELDS:
            d[k] = json.loads(d[k] or "null") or ({} if k == "look" else [])
        return d

    def photo(self, pid: str) -> dict | None:
        return self._photo(self.one("SELECT * FROM photos WHERE id=?", (pid,)))

    def by_sha(self, sha: str) -> dict | None:
        return self._photo(self.one("SELECT * FROM photos WHERE sha=?", (sha,)))

    def add(self, *, sha: str, name: str, path: str, batch: str = "", by: str = "", source: str = "",
            kind: str = "image", taken: str = "") -> str:
        pid = secrets.token_hex(6)
        self.run("INSERT INTO photos(id, sha, name, path, status, batch, by, source, kind, added, taken) "
                 "VALUES(?,?,?,?,'waiting',?,?,?,?,?,?)",
                 (pid, sha, name[:200], path, batch, by, source, kind, now_iso(), taken))
        return pid

    def update(self, pid: str, **fields) -> None:
        bad = set(fields) - EDITABLE
        if bad:
            raise ValueError(f"unknown photo fields: {sorted(bad)}")
        if not fields:
            return
        vals = [json.dumps(v) if k in JSON_FIELDS else v for k, v in fields.items()]
        self.run(f"UPDATE photos SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",   # noqa: S608 (names from EDITABLE)
                 [*vals, pid])

    def find(self, *, status: str | None = "kept", event: str | None = None, category: str | None = None,
             person: str | None = None, text: str = "", min_score: int = 0, favourite: bool = False,
             batch: str | None = None, kind: str | None = None, sort: str = "newest", limit: int = 60,
             offset: int = 0) -> tuple[list[dict], int]:
        where, args = ["1=1"], []
        for clause, value in (("p.status=?", status), ("p.event=?", event), ("p.category=?", category),
                              ("p.batch=?", batch), ("p.kind=?", kind)):
            if value:
                where.append(clause)
                args.append(value)
        if min_score:
            where.append("p.score>=?")
            args.append(min_score)
        if favourite:
            where.append("p.favourite=1")
        if person:
            where.append("EXISTS (SELECT 1 FROM json_each(p.people) WHERE value=?)")
            args.append(person)
        for word in text.lower().split()[:6]:
            like = "%" + re.sub(r"([%_\\])", r"\\\1", word) + "%"
            where.append("(lower(p.tags||' '||p.caption||' '||p.category||' '||p.people||' '||p.name||' '||"
                         "coalesce(p.taken,'')||' '||coalesce(e.name,'')) LIKE ? ESCAPE '\\')")
            args.append(like)
        order = {"newest": "p.taken DESC, p.id", "oldest": "p.taken, p.id", "best": "p.score DESC, p.id",
                 "worst": "p.score, p.id", "added": "p.added DESC, p.id"}.get(sort, "p.taken DESC, p.id")
        base = f"FROM photos p LEFT JOIN events e ON e.id=p.event WHERE {' AND '.join(where)}"
        total = self.one(f"SELECT count(*) n {base}", args)["n"]
        got = self.rows(f"SELECT p.* {base} ORDER BY {order} LIMIT ? OFFSET ?", [*args, limit, offset])
        return [self._photo(r) for r in got], total

    def counts(self) -> dict[str, int]:
        out = {k: 0 for k in ("waiting", "kept", "check", "discarded", "failed")}
        out.update({r["status"]: r["n"] for r in self.rows("SELECT status, count(*) n FROM photos GROUP BY status")})
        return out

    # -- events ----------
    def event(self, eid: str | None) -> dict | None:
        r = self.one("SELECT * FROM events WHERE id=?", (eid,)) if eid else None
        return dict(r) if r else None

    def events(self) -> list[dict]:
        return [dict(r) for r in self.rows(
            "SELECT e.*, count(p.id) photos, max(p.score) best, "
            "(SELECT id FROM photos c WHERE c.event=e.id AND c.status='kept' AND c.kind='image' "
            " ORDER BY favourite DESC, score DESC LIMIT 1) cover "
            "FROM events e LEFT JOIN photos p ON p.event=e.id AND p.status IN ('kept','check') "
            "GROUP BY e.id ORDER BY e.day DESC, e.name")]

    def ensure_event(self, name: str, day: str, *, activity: str | None = None, auto: bool = False,
                     within: int = 0) -> str:
        """The event with this name on this day (or up to `within` days away), made if there isn't one. A weekly
        "Workshop" stays one event per week."""
        name = re.sub(r"\s+", " ", name).strip()[:80] or "Photos"
        r = self.one("SELECT id FROM events WHERE lower(name)=lower(?) AND abs(julianday(day)-julianday(?))<=? "
                     "ORDER BY abs(julianday(day)-julianday(?)) LIMIT 1", (name, day, within, day))
        if r:
            return r["id"]
        eid = secrets.token_hex(5)
        self.run("INSERT INTO events VALUES(?,?,?,?,?,?)", (eid, name, day, activity, int(auto), now_iso()))
        return eid

    # -- files ----------
    def file(self, photo: dict) -> Path:
        return self.root / photo["path"]

    def _home(self, photo: dict) -> Path:
        """Where this photo's file belongs, from its labels."""
        ev = self.event(photo["event"])
        taken = photo["taken"] or photo["added"]
        ext = Path(photo["path"]).suffix.lower() or ".jpg"
        stem = f"{taken[:10]}_{taken[11:16].replace(':', '')}_{slug(ev['name'] if ev else 'photos')}"
        stem += f"_q{photo['score']:02d}" if photo["kind"] == "image" else "_clip"
        name = f"{stem}_{photo['id'][:6]}{ext}"
        if photo["status"] == "discarded":
            return Path("discarded") / name
        day = (ev or {}).get("day") or taken[:10]
        return Path("library") / day[:4] / f"{day} {folder_name(ev['name'] if ev else 'Photos')}" / name

    def keywords(self, photo: dict) -> list[str]:
        ev = self.event(photo["event"])
        words = [ev["name"] if ev else "", photo["category"], *photo["tags"], *photo["people"]]
        return list(dict.fromkeys(w for w in words if w))

    def file_away(self, pid: str) -> None:
        """Write the labels into the file and move it to where its labels say. Safe to call again and again."""
        with self.lock:
            p = self.photo(pid)
            if p is None or p["status"] in ("waiting", "failed"):
                return
            src, rel = self.file(p), self._home(p)
            if not src.exists():
                return
            dst = self.root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            ev = self.event(p["event"])
            xmp = packet(title=ev["name"] if ev else "", description=p["caption"], keywords=self.keywords(p),
                         people=p["people"], score=p["score"], taken=p["taken"] or "", event=ev["name"] if ev else "")
            old_folder = src.parent
            labelled = None
            if p["kind"] == "image" and p["status"] != "discarded":
                if src.suffix.lower() in (".jpg", ".jpeg"):
                    try:
                        labelled = with_xmp(src.read_bytes(), xmp)
                    except ValueError:
                        labelled = None
                if labelled is None:                       # HEIC, PNG...: the standard sidecar file
                    dst.with_name(dst.name + ".xmp").write_bytes(xmp)
            if labelled is not None:                       # write beside, then swap: a power cut never loses a photo
                tmp = dst.with_name(dst.name + ".part")
                tmp.write_bytes(labelled)
                stat = src.stat()
                os.replace(tmp, dst)
                os.utime(dst, (stat.st_atime, stat.st_mtime))
                if src != dst:
                    src.unlink()
            elif src != dst:
                shutil.move(str(src), str(dst))
            side = src.with_name(src.name + ".xmp")
            if src != dst and side.exists():
                side.unlink()
            if src != dst:
                self.update(pid, path=rel.as_posix())
                self._tidy(old_folder)

    def _tidy(self, folder: Path) -> None:
        """Remove an event folder of ours that has nothing left but its own index."""
        lib = self.root / "library"
        while folder != lib and lib in folder.parents and folder.exists():
            left = [f for f in folder.iterdir() if f.name != "photos.csv"]
            if left:
                return
            shutil.rmtree(folder)
            folder = folder.parent

    def write_index(self, eid: str) -> Path | None:
        """photos.csv in the event's folder: every photo with its labels, readable in Excel."""
        got, _ = self.find(status=None, event=eid, sort="best", limit=100_000)
        got = [p for p in got if p["status"] in ("kept", "check")]
        if not got:
            return None
        folder = self.file(got[0]).parent
        if not folder.is_dir() or folder == self.inner / "waiting":
            return None
        out = folder / "photos.csv"
        with open(out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["file", "score", "taken", "date from", "category", "tags", "people", "faces", "description",
                        "why this score", "original name", "favourite"])
            for p in got:
                w.writerow([_cell(v) for v in (
                    Path(p["path"]).name, p["score"], p["taken"], p["taken_from"], p["category"],
                    ", ".join(p["tags"]), ", ".join(p["people"]), p["faces"], p["caption"],
                    ", ".join(p["look"].get("reasons", [])), p["name"], "yes" if p["favourite"] else "")])
        return out

    # -- throwing away and bringing back ----------
    def discard(self, pid: str, why: str, *, by_person: bool = False) -> None:
        self.update(pid, status="discarded", why=why[:200], discarded_at=now_iso(), touched=int(by_person))
        self.file_away(pid)

    def restore(self, pid: str) -> None:
        self.update(pid, status="kept", why="", discarded_at=None, touched=1)
        self.file_away(pid)

    def erase(self, pid: str) -> None:
        """Gone for good: every copy, the labels and the face templates."""
        with self.lock:
            p = self.photo(pid)
            if p is None:
                return
            src = self.file(p)
            for f in (src, src.with_name(src.name + ".xmp"), *(self.inner / d / f"{pid}.jpg"
                                                               for d in ("thumb", "work", "safe", "safe-thumb"))):
                if f.is_file():
                    f.unlink()
            self.run("DELETE FROM faces WHERE photo=?", (pid,))
            self.run("DELETE FROM photos WHERE id=?", (pid,))
            self._tidy(src.parent)

    def purge(self, now: datetime | None = None, days: int = DISCARD_DAYS) -> int:
        cut = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat(timespec="seconds")
        old = self.rows("SELECT id FROM photos WHERE status='discarded' AND discarded_at<?", (cut,))
        for r in old:
            self.erase(r["id"])
        return len(old)

    def space(self) -> dict[str, float]:
        d = shutil.disk_usage(self.root)
        return {"free_gb": round(d.free / 1e9, 1), "total_gb": round(d.total / 1e9, 1)}


def _cell(v) -> str:
    """Excel must never run a label as a formula."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not s.lstrip("-").replace(".", "").isdigit() else s
