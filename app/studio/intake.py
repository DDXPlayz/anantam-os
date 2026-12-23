"""Taking photos in: hundreds at once, from the browser, a zip or a watched folder, then one by one in the background.

Receiving is quick (the file is written to the waiting line); looking happens on a thread of its own, so the
organisation's work never waits for photos. The waiting line is on disk: a restart carries on where it stopped.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import threading
import time
import zipfile
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2

from app.media.faces import blur_faces, write_jpeg
from app.studio.analyse import (IMAGE_EXT, VIDEO_EXT, Unreadable, distance, exif_of, look, open_image, shrink,
                                taken_at)
from app.studio.library import Library, now_iso
from app.studio.people import FaceReader, People

MAX_PHOTO = 80 * 1024 * 1024
MAX_VIDEO = 2 * 1024 ** 3
MAX_ZIP = 8 * 1024 ** 3
MAX_ZIP_FILES = 5000
MAX_UNZIPPED = 30 * 1024 ** 3
WORK_EDGE = 2160                    # big enough for a full-bleed 1080-wide board at 2x
THUMB_EDGE = 420
TWIN, BURST, BURST_SECONDS = 4, 9, 120
RELIABLE = ("camera", "file name")
KEEP_FROM = 35                      # below this a photo waits for a person instead of going straight in


class NotAPhoto(ValueError):
    pass


def kind_of(name: str) -> str | None:
    ext = Path(name).suffix.lower()
    return "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else None


class Intake:
    def __init__(self, lib: Library, *, faces: FaceReader | None = None, vision=None, timezone_name: str = "UTC",
                 activities: Callable[[], list] = lambda: [], inboxes: list[Path] | None = None,
                 on_settled: Callable[[dict], None] | None = None) -> None:
        self.lib, self.vision = lib, vision
        self.faces = faces or FaceReader()
        self.people = People(lib)
        self.tz = ZoneInfo(timezone_name)
        self.activities = activities
        self.inboxes = [lib.root / "drop-here", *(inboxes or [])]
        self.on_settled = on_settled
        self.errors: list[str] = []
        self.current: str | None = None
        self.paused = False
        self._recent: list[float] = []             # seconds per photo, for an honest "about N minutes left"
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._sizes: dict[str, tuple[int, float]] = {}

    def now(self) -> datetime:
        return datetime.now(self.tz).replace(tzinfo=None, microsecond=0)

    # -- receiving ----------
    def batch(self, by: str, event_name: str = "", day: str = "", source: str = "browser", event: str = "") -> str:
        """One drop. `event` adds to an event that exists; `event_name` starts one; neither sorts by day."""
        if day:
            datetime.strptime(day, "%Y-%m-%d")
        known = self.lib.event(event)
        bid = secrets.token_hex(5)
        self.lib.run("INSERT INTO batches VALUES(?,?,?,?,?,?,?)",
                     (bid, day or (known["day"] if known else ""), known["name"] if known else
                      re.sub(r"\s+", " ", event_name).strip()[:80], known["id"] if known else None, by, source,
                      now_iso()))
        return bid

    def waiting_file(self, name: str) -> Path:
        ext = Path(name).suffix.lower()
        ext = ext if re.fullmatch(r"\.[a-z0-9]{2,5}", ext) else ".bin"
        return self.lib.inner / "waiting" / f"{secrets.token_hex(8)}{ext}"

    def accept(self, path: Path, name: str, batch: str, *, by: str = "", source: str = "browser",
               modified: datetime | None = None) -> dict:
        """Take over a file already written to the waiting folder. Returns {"id", "status"}."""
        kind = kind_of(name)
        size = path.stat().st_size
        try:
            if kind is None:
                raise NotAPhoto(f"{name}: not a photo or a video")
            if size == 0:
                raise NotAPhoto(f"{name}: the file is empty")
            if size > (MAX_PHOTO if kind == "image" else MAX_VIDEO):
                raise NotAPhoto(f"{name}: too large")
            sha = hashlib.sha256()
            with open(path, "rb") as f:
                while chunk := f.read(1 << 20):
                    sha.update(chunk)
            with self.lib.lock:
                old = self.lib.by_sha(sha.hexdigest())
                if old is not None:
                    path.unlink()
                    return {"id": old["id"], "status": "already here"}
                pid = self.lib.add(sha=sha.hexdigest(), name=Path(name).name, path=path.relative_to(
                    self.lib.root).as_posix(), batch=batch, by=by, source=source, kind=kind,
                    taken=modified.isoformat() if modified else "")
        except NotAPhoto:
            path.unlink(missing_ok=True)
            raise
        self._wake.set()
        return {"id": pid, "status": "waiting"}

    def accept_zip(self, path: Path, batch: str, *, by: str = "") -> dict:
        """Every photo in a zip. Members are read one by one and renamed, so a hostile path can go nowhere."""
        out = {"waiting": 0, "already here": 0, "skipped": 0}
        total = 0
        try:
            with zipfile.ZipFile(path) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
                if len(infos) > MAX_ZIP_FILES:
                    raise NotAPhoto(f"the zip has {len(infos)} files; {MAX_ZIP_FILES} is the most at once")
                for i in infos:
                    base = Path(i.filename.replace("\\", "/")).name
                    if kind_of(base) is None or base.startswith("._") or i.flag_bits & 1:
                        out["skipped"] += 1
                        continue
                    limit = MAX_PHOTO if kind_of(base) == "image" else MAX_VIDEO
                    dst, wrote = self.waiting_file(base), 0
                    with z.open(i) as src, open(dst, "wb") as f:
                        while chunk := src.read(1 << 20):
                            wrote += len(chunk)
                            total += len(chunk)
                            if wrote > limit or total > MAX_UNZIPPED:
                                break
                            f.write(chunk)
                    if wrote > limit or total > MAX_UNZIPPED:
                        dst.unlink()
                        if total > MAX_UNZIPPED:
                            raise NotAPhoto("the zip unpacks to more than 30 GB")
                        out["skipped"] += 1
                        continue
                    try:
                        when = datetime(*i.date_time) if i.date_time[0] > 1980 else None
                    except ValueError:
                        when = None
                    try:
                        out[self.accept(dst, base, batch, by=by, source="zip", modified=when)["status"]] += 1
                    except NotAPhoto:
                        out["skipped"] += 1
        except (zipfile.BadZipFile, RuntimeError, EOFError) as exc:
            raise NotAPhoto("that zip file is damaged or locked with a password") from exc
        finally:
            path.unlink(missing_ok=True)
        return out

    def scan_inboxes(self) -> int:
        """Pick up what was copied into a watched folder. Our own drop-here folder is emptied; any other folder
        (a synced Google Drive folder, a camera card) is only read, never changed."""
        n, batches = 0, {}
        own = self.lib.root / "drop-here"
        for box in self.inboxes:
            if not box.is_dir():
                continue
            for f in sorted(box.rglob("*")):
                if f.is_symlink() or not f.is_file() or kind_of(f.name) is None or f.name.startswith("."):
                    continue
                stat = f.stat()
                mark = f"{stat.st_size}:{stat.st_mtime_ns}"
                key = str(f)
                seen = self.lib.one("SELECT mark FROM seen WHERE path=?", (key,))
                if seen and seen["mark"] == mark:
                    continue
                if self._sizes.get(key) != (stat.st_size, stat.st_mtime):
                    self._sizes[key] = (stat.st_size, stat.st_mtime)       # still being copied: look again next time
                    continue
                self._sizes.pop(key, None)
                sub = f.relative_to(box).parts[0] if len(f.relative_to(box).parts) > 1 else ""
                bid = batches.get((box, sub)) or batches.setdefault((box, sub), self.batch(
                    "drop folder", sub, source=f"folder: {box.name}"))
                dst = self.waiting_file(f.name)
                try:
                    shutil.copyfile(f, dst)
                    self.accept(dst, f.name, bid, by="drop folder", source="folder",
                                modified=datetime.fromtimestamp(stat.st_mtime, self.tz).replace(tzinfo=None))
                    n += 1
                except NotAPhoto as exc:
                    self._error(str(exc))
                except OSError as exc:                     # a cloud file that isn't downloaded yet: try next time
                    dst.unlink(missing_ok=True)
                    self._error(f"{f.name}: {type(exc).__name__}")
                    continue
                if box == own:
                    f.unlink()
                else:
                    self.lib.run("INSERT INTO seen VALUES(?,?,'') ON CONFLICT(path) DO UPDATE SET mark=excluded.mark",
                                 (key, mark))
            if box == own:
                for d in sorted((d for d in own.rglob("*") if d.is_dir()), reverse=True):
                    if not any(d.iterdir()):
                        d.rmdir()
        return n

    # -- looking ----------
    def _error(self, text: str) -> None:
        self.errors = [*self.errors[-49:], text[:200]]

    def next_waiting(self) -> str | None:
        r = self.lib.one("SELECT id FROM photos WHERE status='waiting' ORDER BY added, rowid LIMIT 1")
        return r["id"] if r else None

    def process(self, pid: str) -> str:
        """Look at one photo and put it where it belongs. Returns its new status."""
        p = self.lib.photo(pid)
        if p is None or p["status"] != "waiting":
            return p["status"] if p else "gone"
        self.current, t0 = p["name"], time.monotonic()
        try:
            status = self._image(p) if p["kind"] == "image" else self._video(p)
        except Unreadable as exc:
            self.lib.update(pid, status="failed", why=str(exc))
            status = "failed"
        except Exception as exc:  # one odd file must never stop the other 499
            self._error(f"{p['name']}: {type(exc).__name__}: {exc}")
            self.lib.update(pid, status="failed", why=f"could not be processed ({type(exc).__name__})")
            status = "failed"
        finally:
            self.current = None
            self._recent = [*self._recent[-29:], time.monotonic() - t0]
        if p["batch"] and not self.lib.one("SELECT 1 FROM photos WHERE batch=? AND status='waiting' LIMIT 1",
                                           (p["batch"],)):
            self.settle(p["batch"])
        return status

    def _when(self, p: dict, exif: dict) -> tuple[datetime, str]:
        modified = datetime.fromisoformat(p["taken"]) if p["taken"] else None
        when, source = taken_at(p["name"], exif, modified, self.now())
        b = self.lib.one("SELECT day FROM batches WHERE id=?", (p["batch"],))
        if b and b["day"] and source not in RELIABLE:        # the person said which day it was
            return datetime.fromisoformat(f"{b['day']}T{when:%H:%M:%S}"), "you"
        return when, source

    def _event_for(self, p: dict, when: datetime) -> str:
        b = self.lib.one("SELECT day, event_name, event FROM batches WHERE id=?", (p["batch"],))
        if b and b["event"]:
            return b["event"]
        day = when.date().isoformat()
        same_day = [a for a in list(self.activities()) if a.on.isoformat() == day]
        activity = same_day[0] if len(same_day) == 1 else None
        link = f"activity:{activity.id}" if activity else None
        if b and b["event_name"]:
            eid = self.lib.ensure_event(b["event_name"], b["day"] or day, activity=link, within=3)
            self.lib.run("UPDATE batches SET event=? WHERE id=?", (eid, p["batch"]))      # the whole drop, one event
            return eid
        if activity is not None:
            r = self.lib.one("SELECT id FROM events WHERE activity=?", (link,))
            return r["id"] if r else self.lib.ensure_event(activity.description[:80], day, activity=link, auto=True)
        return self.lib.ensure_event("Photos", day, auto=True)

    def _image(self, p: dict) -> str:
        data = self.lib.file(p).read_bytes()
        img = open_image(data)
        exif = exif_of(data)
        found: list = []

        def faces(bgr):
            found.extend(self.faces.read(bgr, templates=self.people.grouping))
            return [box for box, _ in found]
        seen = look(img, name=p["name"], exif=exif, faces=faces)
        when, source = self._when(p, exif)
        work = shrink(img, WORK_EDGE)
        work.save(self.lib.inner / "work" / f"{p['id']}.jpg", "JPEG", quality=92)
        shrink(img, THUMB_EDGE).save(self.lib.inner / "thumb" / f"{p['id']}.jpg", "JPEG", quality=82)
        names = []
        if found and self.people.grouping:
            k = seen.width / max(1, shrink(img, 1280).width)
            names = self.people.record(p["id"], [(tuple(int(v * k) for v in b), v_) for b, v_ in found])
        self.make_safe(p["id"], seen.faces, (seen.width, seen.height))

        words = self.vision.describe(img) if self.vision is not None and not seen.problems else None
        score, reasons = seen.score, list(seen.reasons)
        category = seen.kind if seen.kind != "photo" else (
            "group photo" if len(seen.faces) >= 4 else "people" if seen.faces else "things and places")
        tags, caption = [], ""
        if words:
            category, tags, caption = words["category"], words["tags"], words["description"]
            score = int(round(0.6 * score + 4.0 * words["useful"]))
            if words["problem"]:
                seen.doubts.append(words["problem"])
        ev = self._event_for(p, when)
        status, why = "kept", ""
        if seen.problems:
            status, why = "discarded", "; ".join(seen.problems)
        elif seen.doubts or score < KEEP_FROM:
            status, why = "check", "; ".join(seen.doubts) or "a low score"
        self.lib.update(p["id"], status=status, why=why, event=ev, taken=when.isoformat(), taken_from=source,
                        category=category, tags=tags, caption=caption, people=names, score=score,
                        phash=f"{seen.phash:016x}", width=seen.width, height=seen.height, faces=len(seen.faces),
                        boxes=[list(b) for b in seen.faces],
                        discarded_at=now_iso() if status == "discarded" else None,
                        look={"sharp": round(seen.sharp, 2), "light": round(seen.light, 2),
                              "contrast": round(seen.contrast, 2), "colour": round(seen.colour, 2),
                              "detail": round(seen.detail, 2), "reasons": reasons, "camera": exif.get("model", ""),
                              "described": bool(words)})
        if status != "discarded":
            status = self._twins(p["id"]) or status
        self.lib.file_away(p["id"])
        return status

    def make_safe(self, pid: str, boxes: list, size: tuple[int, int]) -> None:
        """The face-blurred copy. Everything that leaves the library uses this one unless consent is recorded."""
        work = self.lib.inner / "work" / f"{pid}.jpg"
        safe = self.lib.inner / "safe" / f"{pid}.jpg"
        if not boxes:
            safe.unlink(missing_ok=True)
            return
        img = cv2.imread(str(work))
        k = img.shape[1] / max(1, size[0])
        write_jpeg(blur_faces(img, [tuple(int(v * k) for v in b) for b in boxes]), safe, 92)

    def _twins(self, pid: str) -> str | None:
        """Of near-identical shots keep the best one. Anything a person touched, starred or used is never demoted."""
        p = self.lib.photo(pid)
        mine, when = int(p["phash"], 16), datetime.fromisoformat(p["taken"])
        for r in self.lib.rows("SELECT id, phash, taken, score, favourite, touched, used FROM photos WHERE id<>? AND "
                               "event=? AND status IN ('kept','check') AND phash IS NOT NULL", (pid, p["event"])):
            d = distance(mine, int(r["phash"], 16))
            close = abs((datetime.fromisoformat(r["taken"]) - when).total_seconds()) <= BURST_SECONDS
            if d > (BURST if close and p["taken_from"] in RELIABLE else TWIN):
                continue
            safe = r["favourite"] or r["touched"] or r["used"]
            if safe or r["score"] >= p["score"]:
                self.lib.update(pid, status="discarded", why="nearly the same as a better one", same_as=r["id"],
                                discarded_at=now_iso())
                return "discarded"
            self.lib.update(r["id"], same_as=pid)
            self.lib.discard(r["id"], "nearly the same as a better one")
        return None

    def _video(self, p: dict) -> str:
        cap = cv2.VideoCapture(str(self.lib.file(p)))
        frame = None
        try:
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if n > 30:
                cap.set(cv2.CAP_PROP_POS_FRAMES, n // 3)
            ok, frame = cap.read()
            fps = cap.get(cv2.CAP_PROP_FPS) or 0
        finally:
            cap.release()
        if not ok or frame is None:
            raise Unreadable("the video could not be opened")
        h, w = frame.shape[:2]
        k = min(1.0, THUMB_EDGE / max(h, w))
        write_jpeg(cv2.resize(frame, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA),
                   self.lib.inner / "thumb" / f"{p['id']}.jpg", 82)
        when, source = self._when(p, {})
        secs = round(n / fps) if fps else 0
        self.lib.update(p["id"], status="kept", event=self._event_for(p, when), taken=when.isoformat(),
                        taken_from=source, category="video clip", width=w, height=h,
                        look={"seconds": secs, "reasons": []})
        self.lib.file_away(p["id"])
        return "kept"

    def settle(self, batch: str) -> None:
        """The last photo of a drop is done: give the event its real day and write its index."""
        b = self.lib.one("SELECT * FROM batches WHERE id=?", (batch,))
        ids = [r["event"] for r in self.lib.rows(
            "SELECT DISTINCT event FROM photos WHERE batch=? AND event IS NOT NULL",
                                                 (batch,))]
        for eid in ids:
            ev = self.lib.event(eid)
            days = Counter(r["taken"][:10] for r in self.lib.rows(
                "SELECT taken FROM photos WHERE event=? AND taken_from IN ('camera','file name','you') "
                "AND status IN ('kept','check')", (eid,)))
            if ev and not ev["auto"] and b and not b["day"] and days:
                day = days.most_common(1)[0][0]
                if day != ev["day"]:
                    self.lib.run("UPDATE events SET day=? WHERE id=?", (day, eid))
                    self.refile(eid)
            self.lib.write_index(eid)
        if self.on_settled is not None and b is not None:
            self.on_settled(self.summary(batch))

    def refile(self, eid: str) -> None:
        for r in self.lib.rows("SELECT id FROM photos WHERE event=? AND status IN ('kept','check')", (eid,)):
            self.lib.file_away(r["id"])
        self.lib.write_index(eid)

    def summary(self, batch: str) -> dict:
        b = dict(self.lib.one("SELECT * FROM batches WHERE id=?", (batch,)) or {})
        got = {r["status"]: r["n"] for r in self.lib.rows(
            "SELECT status, count(*) n FROM photos WHERE batch=? GROUP BY status", (batch,))}
        return {"id": batch, "event": b.get("event_name", ""), "by": b.get("by", ""), "created": b.get("created", ""),
                "source": b.get("source", ""), "total": sum(got.values()),
                **{k: got.get(k, 0) for k in ("waiting", "kept", "check", "discarded", "failed")}}

    def progress(self) -> dict:
        c = self.lib.counts()
        pace = sum(self._recent) / len(self._recent) if self._recent else 0
        recent = [self.summary(r["id"]) for r in self.lib.rows("SELECT id FROM batches ORDER BY rowid DESC LIMIT 12")]
        return {"counts": c, "working_on": self.current, "paused": self.paused,
                "seconds_left": int(c["waiting"] * pace) if pace else None,
                "batches": [b for b in recent if b["total"]][:6], "errors": self.errors[-5:]}

    # -- the background thread ----------
    def drain(self, limit: int | None = None) -> int:
        n = 0
        while (limit is None or n < limit) and not self._stop.is_set() and (pid := self.next_waiting()):
            self.process(pid)
            n += 1
        return n

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            scanned = 0.0
            while not self._stop.is_set():
                try:
                    if not self.paused:
                        if time.monotonic() - scanned > 20:
                            self.scan_inboxes()
                            scanned = time.monotonic()
                        if self.drain(1):
                            continue
                except Exception as exc:  # keep the line moving whatever happens
                    self._error(f"photo line: {type(exc).__name__}: {exc}")
                self._wake.wait(5)
                self._wake.clear()
        self._thread = threading.Thread(target=loop, name="photo-intake", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=30)
            self._thread = None

    def daily(self, now: datetime | None = None) -> int:
        old = (now or datetime.now(timezone.utc)) - timedelta(days=2)
        known = {self.lib.root / r["path"] for r in self.lib.rows(
            "SELECT path FROM photos WHERE status IN ('waiting','failed')")}
        for f in (self.lib.inner / "waiting").iterdir():       # half-sent uploads nobody finished
            if f not in known and f.stat().st_mtime < old.timestamp():
                os.unlink(f)
        return self.lib.purge(now)
