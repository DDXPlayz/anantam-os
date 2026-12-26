"""Face detection and blurring, on Anantam's own machine only (children's photos never go to outside AI).

Blurring is the default for every face: a face is shown only when a matching consent record exists, which
the gate checks. Detection errs towards finding faces (extra blur is safe; a missed face is not).
"""
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

import cv2
import numpy as np

_CASCADES = ["haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"]

# YuNet (the face-sign-in detector, ADR-0012) finds side-on, small and partly covered faces that Haar misses. It is
# used on every path whenever its model file is installed and matches MODELS.sha256; Haar is only the fallback.
YUNET = "face_detection_yunet_2023mar.onnx"
YUNET_SCORE = 0.6          # low on purpose: blurring one face too many is fine; missing one is not
YUNET_EDGE = 1600          # long edge YuNet looks at; boxes are scaled back to the full photo
_yunet = None
_yunet_problem: str | None = None
_yunet_lock = threading.Lock()


def _model_dir() -> Path:
    return Path(os.environ.get("FACE_MODEL_DIR", "models/face"))


def _verified(model_dir: Path) -> str | None:
    """None when the YuNet file is there and matches the lock file; otherwise why not."""
    model, lock = model_dir / YUNET, model_dir / "MODELS.sha256"
    if not model.is_file():
        return f"{model} is not installed (run python -m app.identity.face_models)"
    if not lock.is_file():
        return f"{lock} is missing (run python -m app.identity.face_models)"
    want = next((ln.split()[0] for ln in lock.read_text().splitlines() if ln.split()[1:] == [YUNET]), None)
    if want != hashlib.sha256(model.read_bytes()).hexdigest():
        return f"{YUNET} does not match MODELS.sha256; refusing to load it"
    return None


def _load_yunet():
    """The YuNet detector, or None (and the reason in _yunet_problem). Loaded once."""
    global _yunet, _yunet_problem
    if _yunet is None and _yunet_problem is None:
        problem = _verified(_model_dir())
        if problem is None:
            try:
                _yunet = cv2.FaceDetectorYN.create(str(_model_dir() / YUNET), "", (320, 320), YUNET_SCORE, 0.3, 5000)
            except Exception as exc:  # an OpenCV without the DNN module, or a damaged file
                problem = f"YuNet could not be loaded: {type(exc).__name__}"
        _yunet_problem = problem
    return _yunet


def finder() -> tuple[str, str]:
    """("yunet", "") or ("haar", why YuNet isn't in use): for the founder's ops warning."""
    with _yunet_lock:
        _load_yunet()
        return ("yunet", "") if _yunet is not None else ("haar", _yunet_problem or "YuNet is not installed")


def reset_finder() -> None:
    """Forget the loaded detector (tests, or after installing the model)."""
    global _yunet, _yunet_problem
    with _yunet_lock:
        _yunet, _yunet_problem = None, None


def _detect_yunet(det, image: np.ndarray) -> list[tuple[int, int, int, int]]:
    H, W = image.shape[:2]
    scale = min(1.0, YUNET_EDGE / max(H, W))
    small = cv2.resize(image, (max(1, int(W * scale)), max(1, int(H * scale)))) if scale < 1 else image
    h, w = small.shape[:2]
    det.setInputSize((w, h))
    _, rows = det.detect(small)
    boxes = []
    for row in rows if rows is not None else []:
        x, y, fw, fh = (float(v) / scale for v in row[:4])
        x0, y0 = max(0, int(x)), max(0, int(y))
        boxes.append((x0, y0, max(1, min(int(fw), W - x0)), max(1, min(int(fh), H - y0))))
    return _merge(boxes)


def _haar() -> list:
    return [cv2.CascadeClassifier(cv2.data.haarcascades + name) for name in _CASCADES]


def detect_faces(image: np.ndarray) -> list[tuple[int, int, int, int]]:
    with _yunet_lock:
        det = _load_yunet()
        if det is not None:
            return _detect_yunet(det, image)
    return _detect_haar(image)


def _detect_haar(image: np.ndarray) -> list[tuple[int, int, int, int]]:
    gray = cv2.equalizeHist(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
    min_side = max(24, min(gray.shape[:2]) // 40)
    boxes: list[tuple[int, int, int, int]] = []
    for det in _haar():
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
