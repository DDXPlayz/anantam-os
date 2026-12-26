"""Reel drafts from photos: 9:16, gentle zoom on each photo, crossfades, H.264 (what Instagram expects).

Only face-safe copies go in. No music: Instagram's API can't add songs from its library, so a person adds a
trending sound in the app when posting (founder decision D10).
"""
from __future__ import annotations

import subprocess

import cv2
import imageio_ffmpeg
import numpy as np

from app.media.faces import read_image


def cover_crop(img: np.ndarray, w: int, h: int, zoom: float = 1.0) -> np.ndarray:
    """Fill a w x h frame from the image's centre, zoomed in by `zoom` (>= 1)."""
    ih, iw = img.shape[:2]
    scale = max(w / iw, h / ih) * zoom
    rw, rh = int(iw * scale + 0.5), int(ih * scale + 0.5)
    resized = cv2.resize(img, (rw, rh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    x, y = (rw - w) // 2, (rh - h) // 2
    return resized[y:y + h, x:x + w]


def frames(images: list[np.ndarray], w: int, h: int, fps: int, per: float, fade: float):
    n_each, n_fade = max(1, int(per * fps)), int(fade * fps)
    for i, img in enumerate(images):
        for f in range(n_each):
            zoom = 1.0 + 0.08 * f / n_each                     # slow push-in
            frame = cover_crop(img, w, h, zoom)
            if i + 1 < len(images) and f >= n_each - n_fade:
                nxt = cover_crop(images[i + 1], w, h, 1.0)
                a = (f - (n_each - n_fade)) / max(1, n_fade)
                frame = cv2.addWeighted(frame, 1 - a, nxt, a, 0)
            yield frame


def make_reel(paths: list[str], out_path: str, *, width: int = 1080, height: int = 1920, fps: int = 30,
              per_photo: float = 2.2, fade: float = 0.4, max_photos: int = 8) -> str:
    images = [img for img in (read_image(p) for p in paths[:max_photos]) if img is not None]
    if len(images) < 2:
        raise ValueError("a reel needs at least 2 readable photos")
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{width}x{height}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart", out_path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)     # noqa: S603 (fixed binary)
    try:
        for frame in frames(images, width, height, fps, per_photo, fade):
            proc.stdin.write(np.ascontiguousarray(frame).tobytes())
        proc.stdin.close()
        err = proc.stderr.read()
        if proc.wait(timeout=300) != 0:
            raise RuntimeError(f"ffmpeg failed: {err[:200]!r}")
    finally:
        if proc.poll() is None:
            proc.kill()
    return out_path
