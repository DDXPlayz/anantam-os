"""Face detection and blurring, on Anantam's own machine only (children's photos never go to outside AI).

Blurring is the default for every face: a face is shown only when a matching consent record exists, which
the gate checks. Detection errs towards finding faces (extra blur is safe; a missed face is not).
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

_CASCADES = ["haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"]


def _detectors() -> list:
    return [cv2.CascadeClassifier(cv2.data.haarcascades + name) for name in _CASCADES]


def detect_faces(image: np.ndarray) -> list[tuple[int, int, int, int]]:
    gray = cv2.equalizeHist(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
    min_side = max(24, min(gray.shape[:2]) // 40)
    boxes: list[tuple[int, int, int, int]] = []
    for det in _detectors():
        for flip in (False, True):
            g = cv2.flip(gray, 1) if flip else gray
            for (x, y, w, h) in det.detectMultiScale(g, scaleFactor=1.1, minNeighbors=4, minSize=(min_side, min_side)):
                if flip:
                    x = gray.shape[1] - x - w
                boxes.append((int(x), int(y), int(w), int(h)))
    return _merge(boxes)


def _merge(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    out: list[tuple[int, int, int, int]] = []
    for b in sorted(boxes, key=lambda b: -b[2] * b[3]):
        if not any(_overlap(b, o) > 0.3 for o in out):
            out.append(b)
    return out


def _overlap(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / float(min(aw * ah, bw * bh) or 1)


def blur_faces(image: np.ndarray, boxes: list[tuple[int, int, int, int]], pad: float = 0.35) -> np.ndarray:
    out = image.copy()
    H, W = out.shape[:2]
    for (x, y, w, h) in boxes:
        px, py = int(w * pad), int(h * pad)
        x0, y0, x1, y1 = max(0, x - px), max(0, y - py), min(W, x + w + px), min(H, y + h + py)
        region = out[y0:y1, x0:x1]
        if region.size == 0:
            continue
        # Pixelate, then blur: unrecognisable and not reversible.
        small = cv2.resize(region, (max(1, (x1 - x0) // 16), max(1, (y1 - y0) // 16)), interpolation=cv2.INTER_LINEAR)
        region = cv2.resize(small, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST)
        out[y0:y1, x0:x1] = cv2.GaussianBlur(region, (0, 0), sigmaX=max(3, (x1 - x0) / 12))
    return out


def read_image(path: str | Path) -> np.ndarray | None:
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def write_jpeg(image: np.ndarray, path: str | Path, quality: int = 90) -> None:
    ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise ValueError("could not encode image")
    Path(path).write_bytes(buf.tobytes())


def sharpness(image: np.ndarray) -> float:
    """Higher = sharper. Used to drop blurry shots from a photo dump."""
    return float(cv2.Laplacian(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
