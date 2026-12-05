"""Fetch the two face models once, onto this server (or the PC): `python -m app.identity.face_models`.

Both come from OpenCV's model zoo (Apache-2.0): YuNet for finding faces, SFace for the 128-number template.
They are downloaded from GitHub, never called as a service: after this, face sign-in runs offline.
The first download writes the files' SHA-256 to MODELS.sha256 next to them; every later load checks the
files against it, so a swapped model is refused. Compare the hashes with the Git LFS ids on
github.com/opencv/opencv_zoo if you want to pin them by hand.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

from app.identity.face import DETECTOR, MODEL_DIR, RECOGNIZER

BASE = "https://github.com/opencv/opencv_zoo/raw/main/models/"
SOURCES = {DETECTOR: BASE + "face_detection_yunet/" + DETECTOR,
           RECOGNIZER: BASE + "face_recognition_sface/" + RECOGNIZER}
LOCK = "MODELS.sha256"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_installed(model_dir: Path) -> None:
    lock = model_dir / LOCK
    if not lock.is_file():
        raise RuntimeError(f"{lock} missing: run python -m app.identity.face_models")
    for line in lock.read_text().splitlines():
        digest, name = line.split()
        if _sha(model_dir / name) != digest:
            raise RuntimeError(f"{name} does not match {LOCK}; refusing to load it")


def fetch(model_dir: Path = MODEL_DIR) -> None:
    model_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for name, url in SOURCES.items():
        dest = model_dir / name
        if not dest.is_file():
            print(f"downloading {name} ...")
            with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 (fixed https URLs above)
                data = r.read()
            if not data.startswith(b"\x08") or len(data) < 100_000:
                raise RuntimeError(f"{name}: the download is not an ONNX model ({len(data)} bytes)")
            dest.write_bytes(data)
        lines.append(f"{_sha(dest)}  {name}")
    lock = model_dir / LOCK
    if lock.is_file() and lock.read_text().split() != "\n".join(lines).split():
        raise RuntimeError(f"model files differ from {lock}; delete the folder to start over")
    lock.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"face models ready in {model_dir}")


def check(image: Path, model_dir: Path = MODEL_DIR) -> None:
    """`python -m app.identity.face_models check photo.jpg`: what the engine sees in one picture (nothing stored)."""
    from app.identity.face import OpenCVFaceEngine
    faces = OpenCVFaceEngine(model_dir).analyze(image.read_bytes())
    print(f"{len(faces)} face(s)")
    for f in faces:
        print(f"  box={tuple(round(float(v)) for v in f.box)} score={f.score:.2f} yaw={f.yaw:+.2f} "
              f"template={'yes' if f.embedding is not None else 'no (one face only)'}")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "check":
        check(Path(sys.argv[2]))
    else:
        fetch(Path(sys.argv[1]) if len(sys.argv) > 1 else MODEL_DIR)
