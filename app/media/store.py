"""Media store: photos and clips from the team, kept on Anantam's own disk (participant data).

Every image is processed once: faces detected and a blurred copy written. Only blurred copies are ever
offered for posting until consent records name the people in a photo.
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.media.faces import blur_faces, detect_faces, read_image, sharpness, write_jpeg

MAX_BYTES = 20 * 1024 * 1024          # Telegram's bot download limit


@dataclass
class MediaAsset:
    sha256: str
    kind: str                          # image, video, voice, document
    path: str                          # original, never published as is
    activity: str | None = None        # "activity:<id>"
    faces: int | None = None
    blurred_path: str | None = None
    sharpness: float = 0.0
    width: int = 0
    height: int = 0
    source: str = ""
    consent_scopes: list[str] = field(default_factory=list)   # set only from a verified class consent record
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: secrets.token_hex(6))

    @property
    def shows_faces(self) -> bool:
        return (self.kind == "image" and bool(self.faces) and "social" in self.consent_scopes
                and bool(self.path) and Path(self.path).exists())

    @property
    def postable_path(self) -> str | None:
        """The version that may be used in a social post: unblurred only with a class consent for social."""
        if self.faces is None:
            return None
        if self.shows_faces:
            return self.path
        if self.kind == "video":                       # only reels we built from face-safe photos
            return self.path if self.faces == 0 else None
        if self.kind != "image":
            return None
        return self.blurred_path if self.faces else self.path


class MediaStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        (self.root / "original").mkdir(parents=True, exist_ok=True)
        (self.root / "safe").mkdir(parents=True, exist_ok=True)
        self.assets: dict[str, MediaAsset] = {}

    def by_hash(self, sha: str) -> MediaAsset | None:
        return next((a for a in self.assets.values() if a.sha256 == sha), None)

    def for_activity(self, activity: str) -> list[MediaAsset]:
        return [a for a in self.assets.values() if a.activity == activity]

    def add(self, data: bytes, kind: str, *, activity: str | None = None, source: str = "") -> MediaAsset:
        if len(data) > MAX_BYTES:
            raise ValueError("file too large")
        sha = hashlib.sha256(data).hexdigest()
        existing = self.by_hash(sha)
        if existing is not None:
            if activity and not existing.activity:
                existing.activity = activity
            return existing
        ext = {"image": ".jpg", "video": ".mp4", "voice": ".ogg", "audio": ".ogg"}.get(kind, ".bin")
        path = self.root / "original" / f"{sha[:24]}{ext}"
        path.write_bytes(data)
        asset = MediaAsset(sha, kind, str(path), activity=activity, source=source)
        if kind == "image":
            self.process(asset)
        self.assets[asset.id] = asset
        return asset

    def process(self, asset: MediaAsset) -> None:
        img = read_image(asset.path)
        if img is None:
            asset.faces = None                     # unreadable: never postable
            return
        asset.height, asset.width = img.shape[:2]
        asset.sharpness = sharpness(img)
        boxes = detect_faces(img)
        asset.faces = len(boxes)
        if boxes:
            safe = self.root / "safe" / f"{asset.sha256[:24]}-blurred.jpg"
            write_jpeg(blur_faces(img, boxes), safe)
            asset.blurred_path = str(safe)

    def instagram_copy(self, asset: MediaAsset) -> str | None:
        """The postable (face-safe) file in a shape Instagram accepts: itself, or a centre-cropped copy of it."""
        src = asset.postable_path
        if not src or asset.kind != "image":
            return src
        from app.departments.post_limits import fit_instagram_image
        return fit_instagram_image(src, self.root / "safe")

    def _drop_copies(self, *paths: str | None) -> None:
        from app.departments.post_limits import instagram_copy_path
        for p in paths:
            if p:
                instagram_copy_path(p, self.root / "safe").unlink(missing_ok=True)

    def add_reel(self, path: str, activity: str | None) -> MediaAsset:
        """Register a reel we rendered from face-safe photos (so the video itself is face-safe)."""
        data = Path(path).read_bytes()
        asset = MediaAsset(hashlib.sha256(data).hexdigest(), "video", path, activity=activity, faces=0,
                           source="reel")
        self.assets[asset.id] = asset
        return asset

    def purge_originals(self, now: datetime, days: int) -> int:
        """Delete unblurred originals that show faces after `days`, unless a class consent covers them.
        The face-blurred copy stays, so nothing already drafted breaks."""
        n = 0
        for a in self.assets.values():
            if (a.kind == "image" and a.faces and not a.consent_scopes and a.path and a.blurred_path
                    and now - a.created_at > timedelta(days=days) and Path(a.path).exists()):
                Path(a.path).unlink()
                self._drop_copies(a.path)              # its Instagram-shaped copy goes with it
                a.path = ""
                n += 1
        return n

    def delete_activity(self, activity: str) -> list[str]:
        """Remove every file of a session (a guardian's or school's request). Returns the removed asset ids."""
        removed = []
        for a in list(self.for_activity(activity)):
            for p in (a.path, a.blurred_path):
                if p and Path(p).exists():
                    Path(p).unlink()
            self._drop_copies(a.path, a.blurred_path)
            self.assets.pop(a.id)
            removed.append(a.id)
        return removed

    def add_cover(self, path: str, activity: str | None) -> MediaAsset:
        """A branded cover made from a face-safe photo: never shows faces, always postable."""
        data = Path(path).read_bytes()
        asset = MediaAsset(hashlib.sha256(data).hexdigest(), "image", path, activity=activity, faces=0,
                           source="cover", sharpness=0.0)
        self.assets[asset.id] = asset
        return asset

    def pick_for_dump(self, activity: str, limit: int = 10) -> list[MediaAsset]:
        """Best postable photos for a carousel: sharp, landscape or square first, no duplicates."""
        imgs = [a for a in self.for_activity(activity)
                if a.kind == "image" and a.postable_path and a.source != "cover"]
        imgs.sort(key=lambda a: -a.sharpness)
        return imgs[:limit]
