"""Posts a person designed themselves (ADR-0034): their finished pictures or video in, the same draft as any other out.

Nothing is redrawn. Each file is checked, turned into what the platforms accept, and shown exactly as it will go out.
From there it is an ordinary studio draft: the same approval desk, the same planned time, the same publisher.

Uploads wait in the library's own folder until a post uses them, and never come from anywhere a page can read: only
the finished version is shown. Faces are treated as they are on every photo: hidden, unless a permission is recorded
for this very design, or its maker has said that there is no real face in it (a face-finder takes some lettering for
one). Either way, whoever approves it has to look for faces before anything goes out.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import cv2
import imageio_ffmpeg
from PIL import Image

from app.departments.post_limits import IG_MAX_RATIO, IG_MIN_RATIO
from app.media.faces import blur_faces
from app.studio.analyse import IMAGE_EXT, Unreadable, open_image, shrink, to_bgr
from app.studio.library import now_iso

VIDEO_IN = {".mp4", ".mov", ".m4v"}
MAX_IMAGE = 40 * 1024 * 1024
MAX_VIDEO = 300 * 1024 * 1024            # the most Instagram takes
MAX_PAGES = 10                           # and the most pictures in one post
SECONDS = (3, 15 * 60)
CODECS = {"avc1", "h264", "hvc1", "hev1", "hevc"}
EDGE, FIND_EDGE, SMALL = 2160, 1280, 1000
LOOKS = 16                               # frames of a video looked at for faces
KEEP_WAITING = 2 * 86400
ID = re.compile(r"[0-9a-f]{16}")
MAY_CHANGE = {"headline", "caption", "channel", "post_at", "files", "brief"}


class NotUsable(ValueError):
    """A file that can't be posted. The text is shown to the person."""


def kind_of(name: str) -> str | None:
    ext = Path(name).suffix.lower()
    return "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_IN else None


def consent_id(d: dict) -> str:
    """Whose permission a design needs: this design with these files. Other files need asking again."""
    return f"own-{d['id']}-{hashlib.sha256('|'.join(sorted(f['id'] for f in d['files'])).encode()).hexdigest()[:10]}"


class OwnDesigns:
    def __init__(self, studio, faces: Callable[[], object]) -> None:
        self.studio, self.faces = studio, faces
        self.root = studio.lib.inner / "own"
        self.waiting = self.root / "waiting"
        self.waiting.mkdir(parents=True, exist_ok=True)

    # -- files ----------
    def receive(self, path: Path, name: str, by: str) -> dict:
        """Check one uploaded file and keep a clean copy (upright, sRGB, no location or camera data)."""
        kind, fid = kind_of(name), secrets.token_hex(8)
        name = re.sub(r"[<>\"\x00-\x1f]", "", Path(name).name)[:120]
        dst = self.waiting / f"{fid}{'.png' if kind == 'image' else '.mp4'}"
        try:
            if kind is None:
                raise NotUsable("use a PNG, JPG, WEBP or HEIC picture, or an MP4 or MOV video")
            facts = self._image(path, dst) if kind == "image" else self._video(path, dst)
        except NotUsable:
            dst.unlink(missing_ok=True)
            raise
        finally:
            path.unlink(missing_ok=True)
        meta = {"id": fid, "name": name, "kind": kind, **facts}
        (self.waiting / f"{fid}.json").write_text(json.dumps(dict(meta, by=by)), encoding="utf-8")
        return meta

    @staticmethod
    def _image(src: Path, dst: Path) -> dict:
        if src.stat().st_size > MAX_IMAGE:
            raise NotUsable(f"larger than {MAX_IMAGE // 1024 ** 2} MB")
        try:
            img = open_image(src.read_bytes())
        except Unreadable as exc:
            raise NotUsable("this picture can't be opened") from exc
        if min(img.size) < 320:
            raise NotUsable(f"only {img.width} × {img.height} pixels. Export it at 1080 wide or more")
        img = shrink(img, EDGE)
        img.save(dst, "PNG", compress_level=3)
        return {"w": img.width, "h": img.height, "seconds": 0, "sound": False}

    @staticmethod
    def _video(src: Path, dst: Path) -> dict:
        if src.stat().st_size > MAX_VIDEO:
            raise NotUsable(f"larger than {MAX_VIDEO // 1024 ** 2} MB, the most Instagram takes")
        with open(src, "rb") as f:
            if f.read(12)[4:8] not in (b"ftyp", b"moov", b"wide", b"mdat", b"free"):
                raise NotUsable("this isn't an MP4 or MOV video")
        # The pictures are copied untouched; the container is written again, without the phone's location data.
        cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-nostdin", "-hide_banner", "-protocol_whitelist", "file",
               "-f", "mov", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-c:v", "copy",
               "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dst)]
        try:
            done = subprocess.run(cmd, capture_output=True, timeout=600)     # noqa: S603 (fixed binary)
        except subprocess.TimeoutExpired as exc:
            raise NotUsable("this video took too long to read") from exc
        said = done.stderr.decode("utf-8", "replace")
        clip = cv2.VideoCapture(str(dst)) if done.returncode == 0 else None
        try:
            ok, frame = clip.read() if clip is not None else (False, None)
            if not ok:
                raise NotUsable("this video can't be opened. Export it as an MP4 (H.264)")
            code = int(clip.get(cv2.CAP_PROP_FOURCC)).to_bytes(4, "little").decode("latin-1").lower()
            fps, count = clip.get(cv2.CAP_PROP_FPS) or 30, clip.get(cv2.CAP_PROP_FRAME_COUNT)
        finally:
            if clip is not None:
                clip.release()
        if code not in CODECS:
            raise NotUsable("Instagram can't play this kind of video. Export it as an MP4 (H.264)")
        seconds = count / fps
        if not SECONDS[0] - 0.1 <= seconds <= SECONDS[1]:
            raise NotUsable(f"{seconds:.0f} seconds long. A reel is between 3 seconds and 15 minutes")
        return {"w": frame.shape[1], "h": frame.shape[0], "seconds": round(seconds, 1), "sound": "Audio:" in said}

    def _take(self, d: dict, ids, by: str) -> list[dict]:
        """The files of a post, in order: ones it has, and ones this person has just uploaded."""
        from app.studio.service import StudioError
        if not isinstance(ids, list) or not all(isinstance(i, str) and ID.fullmatch(i) for i in ids):
            raise StudioError("Pick the files again.")
        ids, have, out, new = list(dict.fromkeys(ids)), {f["id"]: f for f in d["files"]}, [], []
        for i in ids:
            if i in have:
                out.append(have[i])
                continue
            try:
                meta = json.loads((self.waiting / f"{i}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            if not meta or meta.pop("by", None) != by:
                raise StudioError("One of those files isn't here any more. Add it again.")
            out.append(meta)
            new.append(meta)
        if not out:
            raise StudioError("Add your design first.")
        if any(f["kind"] == "video" for f in out) and len(out) > 1:
            raise StudioError("Use one video on its own, or up to 10 pictures.")
        if len(out) > MAX_PAGES:
            raise StudioError(f"That's {len(out)} pictures. One post can have {MAX_PAGES} at most.")
        home = self.root / d["id"]
        home.mkdir(parents=True, exist_ok=True)
        for f in new:
            name = self._name(f)
            shutil.move(str(self.waiting / name), str(home / name))
            (self.waiting / f"{f['id']}.json").unlink(missing_ok=True)
        return out

    @staticmethod
    def _name(f: dict) -> str:
        return f["id"] + (".mp4" if f["kind"] == "video" else ".png")

    def tidy(self) -> None:
        """Uploads nobody made a post from."""
        for f in self.waiting.iterdir():
            if f.stat().st_mtime < time.time() - KEEP_WAITING:
                f.unlink(missing_ok=True)

    def delete(self, did: str) -> None:
        shutil.rmtree(self.root / did, ignore_errors=True)

    # -- the draft ----------
    def create(self, by: str, *, files, title: str, caption: str = "", channel: str = "instagram",
               post_at: str = "") -> dict:
        from app.studio.service import BY_PERSON, CHANNELS, StudioError, _read, _when
        s = self.studio
        title = s.clean("headline", title)
        if not title:
            raise StudioError("Give the post a name, so everyone knows which one it is.")
        if channel not in CHANNELS:
            raise StudioError("Pick Instagram, LinkedIn or X.")
        d = _read(json.dumps({
            "id": secrets.token_hex(5), "at": now_iso(), "by": by, "own": True, "files": [], "not_faces": "",
            "kind": "single", "channel": channel, "format": "post", "brief": title, "event": "", "photos": [],
            "left_out": [], "slides": [], "ground": "", "layout": "", "made_with": "own", "designer": "person",
            "seed": 0, "headline": title, "second": "", "detail": "", "slug": "",
            "caption": s.clean("caption", caption), "written": {"headline": BY_PERSON, "caption": BY_PERSON},
            "written_by": "", "status": "making", "step": "getting it ready", "problem": "", "boards": [], "video": "",
            "checks": [], "faces": [], "blurred": 0, "media": [], "request": "", "post_at": _when(post_at), "rev": 1}))
        self.use(d, files, by)
        s._save(d)
        s.enqueue(d["id"], "boards")
        return d

    def use(self, d: dict, ids, by: str) -> None:
        before = [f["id"] for f in d["files"]]
        d["files"] = self._take(d, ids, by)
        d["kind"] = "reel" if d["files"][0]["kind"] == "video" else "dump" if len(d["files"]) > 1 else "single"
        if sorted(before) != sorted(f["id"] for f in d["files"]):
            d["not_faces"] = ""                          # that was said about the other files

    # -- what will go out ----------
    def _found(self, bgr) -> list[tuple[int, int, int, int]]:
        scale = min(1.0, FIND_EDGE / max(bgr.shape[:2]))
        small = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else bgr
        return [tuple(int(v / scale) for v in box) for box, _ in self.faces().read(small)]

    def build(self, d: dict) -> None:
        """Make the finished version of these files, and say what was done to them."""
        from app.studio.service import look
        s = self.studio
        s.patch(d["id"], step="getting it ready")
        key = "class:" + consent_id(d)
        allowed = "social" in getattr(s.consents().get(key), "scopes", ())
        show = allowed or bool(d["not_faces"])
        out = s.boards / d["id"] / f"r{d['rev']}"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        make = self._reel if d["kind"] == "reel" else self._pictures
        boards, video, seen, checks = make(d, out, show)
        if d["not_faces"]:
            checks.append({"level": "look", "about": "faces", "says": f"{d['not_faces'].title()} said there is no real "
                           "face in this design, so nothing is hidden."})
        elif seen and allowed:
            checks.append({"level": "ok", "about": "faces", "says": "Permission is recorded for the faces in it."})
        elif not seen:
            checks.append({"level": "look", "about": "faces", "says": "No face was found, but a face-finder can miss "
                           "some. Whoever approves it confirms that no face shows without permission."})
        with s.lib.lock:
            now = s.draft(d["id"])
            if now is None or look(now) != look(d):              # changed meanwhile: the newer one is in the line
                shutil.rmtree(out, ignore_errors=True)
                return
            now.update(status="ready", step="", problem="", made_with="own", video=video,
                       boards=[b.relative_to(s.boards).as_posix() for b in boards],
                       faces=[key] if seen and allowed else [], blurred=0 if show else seen)
            now["checks"] = s._word_checks(now) + checks
            s._save(now)
            if not now["request"]:
                for old in (s.boards / d["id"]).iterdir():
                    if old != out:
                        shutil.rmtree(old, ignore_errors=True)
                keep = {self._name(f) for f in now["files"]}
                for f in (self.root / d["id"]).iterdir():
                    if f.name not in keep:
                        f.unlink()
        s.on_change()

    def _pictures(self, d: dict, out: Path, show: bool) -> tuple[list[Path], str, int, list[dict]]:
        boards, seen, hidden, cut, shape, checks = [], 0, 0, [], 0.0, []
        for i, f in enumerate(d["files"], 1):
            with Image.open(self.root / d["id"] / self._name(f)) as opened:
                img = opened.convert("RGB")
            boxes = self._found(to_bgr(img))
            seen += len(boxes)
            if boxes and not show:
                hidden += 1
                img = Image.fromarray(cv2.cvtColor(blur_faces(to_bgr(img), boxes), cv2.COLOR_BGR2RGB))
            if d["channel"] == "instagram":                      # Instagram cuts every page to the first one's shape
                shape = shape or min(IG_MAX_RATIO, max(IG_MIN_RATIO, img.width / img.height))
                fitted = crop(img, shape)
                if fitted.size != img.size:
                    cut.append(i)
                img = fitted
            boards.append(out / f"{i}.jpg")
            img.save(boards[-1], "JPEG", quality=95, subsampling=0)
        if hidden:
            checks.append({"level": "look", "about": "faces", "says": f"A face is hidden in {hidden} "
                           f"picture{'s' if hidden != 1 else ''}, because no permission is recorded for this design. "
                           "If it is only lettering or a drawing, say so here."})
        if cut:
            which = "The picture is" if len(d["files"]) == 1 else f"Picture {', '.join(map(str, cut))}: the edges are"
            checks.append({"level": "look", "about": "design", "says": f"{which} cut to fit Instagram, as you see it "
                           "here. To keep all of it, export every page at 1080 × 1350 or 1080 × 1080."})
        if any(min(f["w"], f["h"]) < SMALL for f in d["files"]):
            checks.append({"level": "look", "about": "design",
                           "says": "It is smaller than 1080 pixels, so it may look soft."})
        return boards, "", seen, checks

    def _reel(self, d: dict, out: Path, show: bool) -> tuple[list[Path], str, int, list[dict]]:
        f, checks = d["files"][0], []
        src = self.root / d["id"] / self._name(f)
        clip, seen, poster = cv2.VideoCapture(str(src)), 0, None
        try:
            count = int(clip.get(cv2.CAP_PROP_FRAME_COUNT))
            for i in range(LOOKS):
                clip.set(cv2.CAP_PROP_POS_FRAMES, int(count * i / LOOKS))
                ok, frame = clip.read()
                if not ok:
                    continue
                boxes = self._found(frame)
                seen = max(seen, len(boxes))
                if poster is None or i == 1:
                    poster = blur_faces(frame, boxes) if boxes and not show else frame
        finally:
            clip.release()
        if poster is None:
            raise ValueError("The video can't be read. Add it again.")
        board, video = out / "1.jpg", ""
        Image.fromarray(cv2.cvtColor(poster, cv2.COLOR_BGR2RGB)).save(board, "JPEG", quality=92)
        if seen and not show:                                    # nothing can hide a face in a moving picture here
            checks.append({"level": "fix", "about": "faces", "says": "A face seems to show in this video and no "
                           "permission is recorded for it, so it can't be sent. Someone who manages people can record "
                           "it. If there is no real face in it, say so here."})
        else:
            shutil.copyfile(src, out / "reel.mp4")
            video = (out / "reel.mp4").relative_to(self.studio.boards).as_posix()
        if abs(f["w"] / f["h"] - 9 / 16) > 0.02:
            checks.append({"level": "look", "about": "design", "says": f"It is {f['w']} × {f['h']}. A reel fills the "
                           "screen at 1080 × 1920."})
        if not f["sound"]:
            checks.append({"level": "look", "about": "design", "says": "This video has no sound."})
        return [board], video, seen, checks


def crop(img: Image.Image, ratio: float) -> Image.Image:
    """The middle of the picture, at this width to height."""
    w, h = img.size
    if abs(w / h - ratio) < 0.005:
        return img
    nw, nh = (round(h * ratio), h) if w / h > ratio else (w, round(w / ratio))
    x, y = (w - nw) // 2, (h - nh) // 2
    return img.crop((x, y, x + nw, y + nh))
