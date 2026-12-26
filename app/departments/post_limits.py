"""What each platform accepts, checked at the moment a post leaves (so a post is never refused for its shape).

- Instagram captions: at most 2,200 characters and 30 hashtags (Instagram's content publishing rules).
- X posts: at most 280 characters, a link counting as 23 (X's t.co rule).
- Instagram feed photos: an aspect ratio from 4:5 (portrait) to 1.91:1 (landscape). Others are refused, so a copy is
  centre-cropped to the nearest allowed shape. The copy is made from the face-safe file only.
"""
from __future__ import annotations

import re
from pathlib import Path

IG_CAPTION_MAX = 2200
IG_HASHTAGS_MAX = 30
X_MAX = 280
X_LINK_LENGTH = 23
IG_MIN_RATIO = 4 / 5            # width / height
IG_MAX_RATIO = 1.91

HASHTAG = re.compile(r"(?<![\w&])#\w+")
LINK = re.compile(r"https?://\S+")


def _cut(text: str, room: int) -> str:
    """At most `room` characters, cut at a word and marked with an ellipsis."""
    if len(text) <= room:
        return text
    head = text[:max(0, room - 1)]
    if " " in head.strip():
        head = head.rstrip().rsplit(" ", 1)[0]
    return head.rstrip(" ,;:-") + "…"


def fit_instagram_caption(caption: str) -> tuple[str, list[str]]:
    """(caption Instagram will accept, what was changed). Extra hashtags go first (the last ones), then the text is
    shortened at a word."""
    notes: list[str] = []
    tags = list(HASHTAG.finditer(caption))
    if len(tags) > IG_HASHTAGS_MAX:
        for m in reversed(tags[IG_HASHTAGS_MAX:]):
            caption = caption[:m.start()].rstrip(" ") + caption[m.end():]
        caption = re.sub(r"[ \t]+\n", "\n", caption).strip()
        notes.append(f"kept the first {IG_HASHTAGS_MAX} of {len(tags)} hashtags")
    if len(caption) > IG_CAPTION_MAX:
        before = len(caption)
        caption = _cut(caption, IG_CAPTION_MAX)
        notes.append(f"shortened the caption from {before} to {len(caption)} characters")
    return caption, notes


def x_length(text: str) -> int:
    """How long X counts a post: every link is 23 characters."""
    return len(LINK.sub("x" * X_LINK_LENGTH, text))


def fit_x(text: str) -> tuple[str, list[str]]:
    """(post X will accept, what was changed): trailing hashtags go first, then the text is shortened at a word."""
    if x_length(text) <= X_MAX:
        return text, []
    before = x_length(text)
    while x_length(text) > X_MAX and (m := re.search(r"\s+#\w+\s*$", text)):
        text = text[:m.start()]
    if x_length(text) > X_MAX:
        links = LINK.findall(text)
        if links:                                           # keep the links whole: shorten the words around them
            words = LINK.sub("", text).strip()
            room = X_MAX - sum(X_LINK_LENGTH + 1 for _ in links)
            text = (_cut(words, max(1, room)) + " " + " ".join(links)).strip()
        else:
            text = _cut(text, X_MAX)
    return text, [f"shortened the post for X from {before} to {x_length(text)} characters"]


def instagram_ratio_ok(width: int, height: int) -> bool:
    return width > 0 and height > 0 and IG_MIN_RATIO - 1e-3 <= width / height <= IG_MAX_RATIO + 1e-3


def instagram_copy_path(src: str, safe_dir: str | Path) -> Path:
    """Where the Instagram-shaped copy of a face-safe file lives (one per source file)."""
    return Path(safe_dir) / f"{Path(src).stem}-ig.jpg"


def fit_instagram_image(src: str, safe_dir: str | Path) -> str:
    """The file to give Instagram: `src` itself when its shape is accepted, else a centre-cropped copy (made once).
    Only ever called with a face-safe file, and the copy is cut from it, so it stays face-safe."""
    from PIL import Image, ImageOps

    dest = instagram_copy_path(src, safe_dir)
    if dest.exists() and dest.stat().st_mtime >= Path(src).stat().st_mtime:
        return str(dest)
    with Image.open(src) as opened:
        img = ImageOps.exif_transpose(opened)
        w, h = img.size
        if instagram_ratio_ok(w, h):
            return src
        if w / h > IG_MAX_RATIO:                            # too wide: keep the middle
            nw = int(h * IG_MAX_RATIO)
            box = ((w - nw) // 2, 0, (w - nw) // 2 + nw, h)
        else:                                               # too tall: keep the middle
            nh = int(w / IG_MIN_RATIO)
            box = (0, (h - nh) // 2, w, (h - nh) // 2 + nh)
        out = img.crop(box).convert("RGB")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        out.save(tmp, "JPEG", quality=92)
        tmp.replace(dest)
    return str(dest)
