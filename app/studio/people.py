"""Who is in a photo. Names are always typed by a person; matching the same face across photos is optional.

Finding faces (to blur them) always runs. Recognising them does not: grouping faces means keeping a face template
for each one, and most faces here are children's. So it is off until the founder or a co-founder switches it on,
it uses only the models already used for face sign-in (OpenCV YuNet + SFace, on this machine, ADR-0012), templates
never leave the library's own database, and "forget" deletes them. A name here never counts as consent.
"""
from __future__ import annotations

import json
import re
import secrets

import cv2
import numpy as np

from app.identity.face import OpenCVFaceEngine
from app.media.faces import detect_faces
from app.studio.library import Library, now_iso

SAME = 0.45            # SFace cosine; stricter than OpenCV's 0.363 because a wrong name is worse than none
FIND_EDGE = 1280


class FaceReader:
    """Finds every face; adds a template per face when asked and the models are installed."""

    def __init__(self, engine: OpenCVFaceEngine | None = None) -> None:
        self.engine = engine or OpenCVFaceEngine()
        self._ready: bool | None = None

    @property
    def installed(self) -> bool:
        return self.engine.available

    def read(self, bgr: np.ndarray, *, templates: bool = False) -> list[tuple[tuple[int, int, int, int], bytes | None]]:
        if not self.installed:
            return [(b, None) for b in detect_faces(bgr)]
        self.engine._load()
        det, rec = self.engine._det, self.engine._rec
        h, w = bgr.shape[:2]
        det.setInputSize((w, h))
        det.setScoreThreshold(0.6)                 # blurring one face too many is fine; missing one is not
        try:
            _, rows = det.detect(bgr)
            out = []
            for row in rows if rows is not None else []:
                x, y, fw, fh = (int(v) for v in row[:4])
                x, y = max(0, x), max(0, y)
                box = (x, y, min(fw, w - x), min(fh, h - y))
                vec = None
                if templates and row[14] >= 0.8 and min(fw, fh) >= 40:
                    v = rec.feature(rec.alignCrop(bgr, row)).flatten().astype(np.float32)
                    vec = (v / (np.linalg.norm(v) or 1.0)).tobytes()
                out.append((box, vec))
            return out
        finally:
            det.setScoreThreshold(0.85)


def clean_name(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[<>\"\x00-\x1f]", "", name)).strip()[:60]


class People:
    def __init__(self, lib: Library) -> None:
        self.lib = lib

    @property
    def grouping(self) -> bool:
        return bool(self.lib.setting("people_grouping", False))

    def switch(self, on: bool) -> None:
        self.lib.set_setting("people_grouping", bool(on))
        if not on:
            self.lib.run("DELETE FROM faces")              # switching off removes every template, not just new ones

    def match(self, vec: bytes) -> str | None:
        """The named person this face belongs to, or None."""
        mine, best, who = np.frombuffer(vec, np.float32), SAME, None
        for r in self.lib.rows("SELECT vec, person FROM faces WHERE person IS NOT NULL AND vec IS NOT NULL"):
            s = float(np.dot(mine, np.frombuffer(r["vec"], np.float32)))
            if s > best:
                best, who = s, r["person"]
        if who is None:
            return None
        r = self.lib.one("SELECT name FROM people WHERE id=?", (who,))
        return r["name"] if r else None

    def record(self, photo: str, faces: list[tuple[tuple[int, int, int, int], bytes | None]]) -> list[str]:
        """Keep this photo's templates and return the people already known in it."""
        self.lib.run("DELETE FROM faces WHERE photo=?", (photo,))
        names = []
        for box, vec in faces:
            if vec is None:
                continue
            name = self.match(vec)
            pid = self.lib.one("SELECT id FROM people WHERE name=?", (name,))["id"] if name else None
            self.lib.run("INSERT INTO faces VALUES(?,?,?,?,?)",
                         (secrets.token_hex(6), photo, json.dumps(box), vec, pid))
            if name:
                names.append(name)
        return list(dict.fromkeys(names))

    def person_id(self, name: str) -> str:
        r = self.lib.one("SELECT id FROM people WHERE lower(name)=lower(?)", (name,))
        if r:
            return r["id"]
        pid = secrets.token_hex(5)
        self.lib.run("INSERT INTO people VALUES(?,?,?)", (pid, name, now_iso()))
        return pid

    def groups(self, limit: int = 40) -> list[dict]:
        """Faces nobody has named yet, the same person together, biggest group first."""
        rows = self.lib.rows("SELECT f.id, f.photo, f.box, f.vec FROM faces f JOIN photos p ON p.id=f.photo "
                             "WHERE f.person IS NULL AND f.vec IS NOT NULL AND p.status IN ('kept','check') LIMIT 4000")
        groups: list[dict] = []
        for r in rows:
            v = np.frombuffer(r["vec"], np.float32)
            near = max(groups, key=lambda g: float(np.dot(g["mean"], v)), default=None)
            if near is not None and float(np.dot(near["mean"], v)) > SAME:
                near["faces"].append(r)
                m = near["mean"] * (len(near["faces"]) - 1) + v
                near["mean"] = m / (np.linalg.norm(m) or 1.0)
            else:
                groups.append({"mean": v, "faces": [r]})
        groups.sort(key=lambda g: -len(g["faces"]))
        return [{"faces": [f["id"] for f in g["faces"]], "photos": len({f["photo"] for f in g["faces"]}),
                 "cover": g["faces"][0]["id"]} for g in groups[:limit]]

    def name_faces(self, face_ids: list[str], name: str) -> list[str]:
        """Give these faces a name. Returns the photos whose labels changed."""
        name = clean_name(name)
        if not name:
            raise ValueError("a name is needed")
        pid, changed = self.person_id(name), []
        known = self.lib.one("SELECT name FROM people WHERE id=?", (pid,))["name"]
        for fid in face_ids:
            r = self.lib.one("SELECT photo FROM faces WHERE id=?", (fid,))
            if r is None:
                continue
            self.lib.run("UPDATE faces SET person=? WHERE id=?", (pid, fid))
            p = self.lib.photo(r["photo"])
            if p and known not in p["people"]:
                self.lib.update(p["id"], people=[*p["people"], known])
                changed.append(p["id"])
        return changed

    def crop(self, face_id: str) -> bytes | None:
        r = self.lib.one("SELECT photo, box FROM faces WHERE id=?", (face_id,))
        if r is None:
            return None
        img = cv2.imread(str(self.lib.inner / "work" / f"{r['photo']}.jpg"))
        p = self.lib.photo(r["photo"])
        if img is None or p is None:
            return None
        k = img.shape[1] / (p["width"] or img.shape[1])
        x, y, w, h = (int(v * k) for v in json.loads(r["box"]))
        pad = int(max(w, h) * 0.25)
        cut = img[max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]
        if cut.size == 0:
            return None
        ok, buf = cv2.imencode(".jpg", cv2.resize(cut, (160, 160), interpolation=cv2.INTER_AREA))
        return buf.tobytes() if ok else None

    def named(self) -> list[dict]:
        return [dict(r) for r in self.lib.rows(
            "SELECT j.value name, count(*) photos FROM photos p, json_each(p.people) j "
            "WHERE p.status IN ('kept','check') GROUP BY j.value ORDER BY photos DESC, name")]

    def forget(self, name: str) -> list[str]:
        """Remove a person: their name from every photo and every template of their face."""
        r = self.lib.one("SELECT id FROM people WHERE lower(name)=lower(?)", (name,))
        if r:
            self.lib.run("DELETE FROM faces WHERE person=?", (r["id"],))
            self.lib.run("DELETE FROM people WHERE id=?", (r["id"],))
        changed = []
        for row in self.lib.rows("SELECT DISTINCT p.id FROM photos p, json_each(p.people) j "
                                 "WHERE lower(j.value)=lower(?)", (name,)):
            p = self.lib.photo(row["id"])
            self.lib.update(p["id"], people=[n for n in p["people"] if n.lower() != name.lower()])
            changed.append(p["id"])
        return changed
