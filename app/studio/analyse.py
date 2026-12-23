"""Looking at one photo, on this machine only: when it was taken, whether it is usable, and how good it is.

Everything here is plain image measurement (OpenCV), so it works with no AI model installed. The optional local
vision model (app/studio/vision.py) only adds words: what is happening in the picture.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import cv2
import numpy as np
from PIL import ExifTags, Image, ImageOps

try:                                        # iPhone photos
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIC = True
except ImportError:
    HEIC = False

Image.MAX_IMAGE_PIXELS = 220_000_000        # a 200 MP phone photo is fine; a decompression bomb is not
LOOK_EDGE = 1280                            # every measurement is made at this size, so scores compare
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".3gp", ".mkv", ".avi", ".webm"}


class Unreadable(Exception):
    pass


@dataclass
class Look:
    """What the measurements say about one photo."""
    width: int
    height: int
    sharp: float                            # 0..1, the sharpest part of the frame (a blurred background is fine)
    light: float                            # 0..1, neither black nor burnt out
    contrast: float
    colour: float
    detail: float                           # entropy: a pocket shot or a wall is near 0
    phash: int
    faces: list[tuple[int, int, int, int]] = field(default_factory=list)      # in full-size pixels
    kind: str = "photo"                     # photo, screenshot, document
    score: int = 0
    reasons: list[str] = field(default_factory=list)          # why the score is what it is, best first
    problems: list[str] = field(default_factory=list)         # why it is not worth keeping
    doubts: list[str] = field(default_factory=list)           # worth a person's look


# -- reading ----------

def open_image(data: bytes) -> Image.Image:
    """Upright, plain RGB, colours converted to sRGB. The original bytes are never changed."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        icc = img.info.get("icc_profile")
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, "white")
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
        if icc and img.mode == "RGB":
            try:
                from PIL import ImageCms
                img = ImageCms.profileToProfile(img, ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                                ImageCms.createProfile("sRGB"), outputMode="RGB")
            except Exception:  # noqa: S110 (a broken colour profile: the plain pixels are close enough)
                pass
        img = img.convert("RGB")
        img.info.pop("icc_profile", None)
        return img
    except Exception as exc:
        raise Unreadable(f"could not be opened ({type(exc).__name__})") from exc


def shrink(img: Image.Image, edge: int) -> Image.Image:
    if max(img.size) <= edge:
        return img
    out = img.copy()
    out.thumbnail((edge, edge), Image.LANCZOS)
    return out


def to_bgr(img: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


# -- when it was taken ----------

_NAME_DATES = [
    # IMG_20261122_101530, PXL_20261122_101530123, VID-20261122-WA0004, Screenshot_20261122-101530
    re.compile(r"(?<!\d)(20\d\d)(\d\d)(\d\d)(?:[_\-T ]?(\d\d)(\d\d)(\d\d))?"),
    # WhatsApp Image 2026-11-22 at 10.15.30, 2026-11-22 10.15.30, Screenshot 2026-11-22 at 10.15.30
    re.compile(r"(?<!\d)(20\d\d)[-_.](\d\d)[-_.](\d\d)(?:(?:\sat)?[ _T-](\d\d)[.:\-_](\d\d)[.:\-_](\d\d))?"),
]


def _plausible(when: datetime | None, now: datetime) -> bool:
    return when is not None and datetime(2000, 1, 2) <= when <= now + timedelta(days=2)


def exif_of(data: bytes) -> dict[str, str]:
    """Camera and capture time only. A GPS position is deliberately never read out."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            exif = img.getexif()
            inner = exif.get_ifd(ExifTags.IFD.Exif)
    except Exception:
        return {}
    out = {}
    for name, value in (("taken", inner.get(0x9003) or inner.get(0x9004) or exif.get(0x0132)),
                        ("make", exif.get(0x010F)), ("model", exif.get(0x0110)), ("software", exif.get(0x0131))):
        if value:
            out[name] = str(value).strip("\x00 ")[:80]
    return out


def taken_at(name: str, exif: dict[str, str], modified: datetime | None, now: datetime) -> tuple[datetime, str]:
    """(local time, where it came from), most trustworthy first."""
    raw = exif.get("taken", "")
    try:
        when = datetime.strptime(raw[:19], "%Y:%m:%d %H:%M:%S")
        if _plausible(when, now):
            return when, "camera"
    except ValueError:
        pass
    for pattern in _NAME_DATES:
        m = pattern.search(name)
        if m:
            try:
                g = [int(x) if x else 0 for x in m.groups()]
                when = datetime(*g)
                if _plausible(when, now):
                    return when, "file name"
            except ValueError:
                continue
    if _plausible(modified, now):
        return modified, "file date"
    return now, "upload day"


# -- measuring ----------

def perceptual_hash(gray: np.ndarray) -> int:
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(small)[:8, :8].flatten()
    bits = low > np.median(low[1:])
    return int(sum(1 << i for i, b in enumerate(bits) if b))


def distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _ramp(value: float, low: float, high: float) -> float:
    return float(min(1.0, max(0.0, (value - low) / (high - low))))


def _sharpness(gray: np.ndarray) -> float:
    """The sharpest tiles, so a portrait with a soft background is not called blurry."""
    lap = cv2.Laplacian(cv2.GaussianBlur(gray, (3, 3), 0), cv2.CV_32F)
    h, w = gray.shape
    th, tw = max(1, h // 8), max(1, w // 8)
    tiles = sorted(float(lap[y:y + th, x:x + tw].var())
                   for y in range(0, h - th + 1, th) for x in range(0, w - tw + 1, tw))
    best = tiles[-max(1, len(tiles) // 8):]
    return float(np.mean(best))


def _flat_share(gray: np.ndarray) -> float:
    """Share of the picture that is one perfectly even tone: screens and scans have a lot, cameras none."""
    h, w = gray.shape[0] // 16, gray.shape[1] // 16
    if not h or not w:
        return 0.0
    blocks = gray[:h * 16, :w * 16].reshape(h, 16, w, 16)
    return float((blocks.max(axis=(1, 3)) - blocks.min(axis=(1, 3)) <= 2).mean())


SCREEN_NAME = re.compile(r"screen[\s_-]?shot|screen[\s_-]?recording|スクリーンショット", re.I)


def look(img: Image.Image, *, name: str = "", exif: dict[str, str] | None = None, faces=None) -> Look:
    """`faces` finds faces in a BGR image; the boxes come back in full-size pixels."""
    exif = exif or {}
    small = shrink(img, LOOK_EDGE)
    bgr = to_bgr(small)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    W, H = img.size
    hist = cv2.calcHist([gray], [0], None, [256], [0, 256]).flatten() / gray.size
    nz = hist[hist > 0]
    entropy = float(-(nz * np.log2(nz)).sum())
    mean, std = float(gray.mean()), float(gray.std())
    dark, burnt = float(hist[:12].sum()), float(hist[250:].sum())
    raw_sharp = _sharpness(gray)
    rg = bgr[..., 2].astype(np.int16) - bgr[..., 1]
    yb = (bgr[..., 2].astype(np.int16) + bgr[..., 1]) // 2 - bgr[..., 0]
    colourful = float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))
    flat = _flat_share(gray)

    light = min(_ramp(mean, 18, 75), 1 - _ramp(mean, 205, 248))
    light *= 1 - 0.7 * _ramp(dark, 0.35, 0.9) - 0.3 * _ramp(burnt, 0.12, 0.5)
    out = Look(width=W, height=H, sharp=_ramp(np.log1p(raw_sharp), 3.2, 7.4), light=max(0.0, light),
               contrast=_ramp(std, 14, 58), colour=_ramp(colourful, 6, 60), detail=_ramp(entropy, 3.0, 7.2),
               phash=perceptual_hash(gray))

    camera = bool(exif.get("make") or exif.get("model"))
    if SCREEN_NAME.search(name) or (not camera and flat > 0.55 and mean > 25 and std > 10):
        out.kind = "screenshot"
    elif (not camera and flat > 0.3 and mean > 170 and colourful < 28
          or mean > 165 and colourful < 14 and flat > 0.12 and std > 25):
        out.kind = "document"

    if faces is not None and out.kind == "photo":
        k = max(img.size) / max(small.size)
        out.faces = [tuple(int(v * k) for v in box) for box in faces(bgr)]
    _judge(out, raw_sharp, mean, dark, burnt, entropy)
    return out


def _judge(p: Look, raw_sharp: float, mean: float, dark: float, burnt: float, entropy: float) -> None:
    edge = max(p.width, p.height)
    size = _ramp(edge, 700, 2400)
    biggest = max((w * h for _, _, w, h in p.faces), default=0) / float(p.width * p.height or 1)
    people = 0.0 if not p.faces else min(1.0, 0.55 + 0.12 * len(p.faces) + 2.5 * min(biggest, 0.1))
    total = (34 * p.sharp + 22 * p.light + 11 * p.contrast + 8 * p.colour + 7 * p.detail + 10 * size + 8 * people)
    if p.sharp < 0.25:
        total -= 14                             # nothing else rescues a blurred photo
    p.score = int(round(min(100.0, max(0.0, total))))

    good = [(p.sharp, "sharp"), (p.light, "well lit"), (p.contrast, "strong contrast"), (p.colour, "rich colour"),
            (size, "large enough for any format")]
    p.reasons = [text for v, text in sorted(good, key=lambda g: -g[0]) if v >= 0.7][:3]
    if len(p.faces) >= 3:
        p.reasons.insert(0, "people together")
    elif p.faces:
        p.reasons.insert(0, "a person in it")

    if p.kind == "screenshot":
        p.problems.append("a screenshot")
    elif p.kind == "document":
        p.doubts.append("looks like a document or a slide")
    if edge < 480:
        p.problems.append(f"too small ({p.width} x {p.height})")
    elif edge < 1000:
        p.reasons.append("small, use it only as a little picture")
    if entropy < 2.6 or (p.detail < 0.2 and p.contrast < 0.1):
        p.problems.append("almost nothing in the picture")
    elif mean < 16 or dark > 0.93:
        p.problems.append("too dark to see")
    elif mean > 246 or burnt > 0.85 and p.kind == "photo":
        p.problems.append("washed out")
    elif p.light < 0.25 and p.kind == "photo":
        p.doubts.append("poor light")
    if not p.problems and p.kind == "photo":
        if p.sharp < 0.12:
            p.problems.append("too blurry")
        elif p.sharp < 0.3:
            p.doubts.append("soft focus")
