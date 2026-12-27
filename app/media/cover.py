"""Brand covers: the first slide of a photo dump, in the brand's colours and type.

Brand values come from settings (BRAND_PRIMARY, BRAND_TEXT, BRAND_FONT, BRAND_LOGO) because the team hasn't
finalised the brand yet; changing them restyles every future cover. Covers are always made from the face-safe
version of a photo.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont, ImageOps

SIZE = (1080, 1350)          # Instagram portrait 4:5

FONT_CANDIDATES = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                   "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
                   r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf",
                   "/System/Library/Fonts/Supplemental/Arial Bold.ttf"]


@dataclass
class BrandKit:
    primary: str = "#0F6E56"
    text: str = "#FFFFFF"
    font: str | None = None
    logo: str | None = None

    @classmethod
    def from_env(cls, env: dict[str, str]) -> BrandKit:
        return cls(env.get("BRAND_PRIMARY") or "#0F6E56", env.get("BRAND_TEXT") or "#FFFFFF",
                   env.get("BRAND_FONT") or None, env.get("BRAND_LOGO") or None)

    def font_at(self, size: int):
        for path in [self.font] + FONT_CANDIDATES:
            if path and os.path.exists(path):
                return ImageFont.truetype(path, size)
        return ImageFont.load_default(size)


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)) if len(h) == 6 else (15, 110, 86)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int, max_lines: int = 2) -> list[str]:
    words, lines, line = text.split(), [], ""
    for w in words:
        trial = f"{line} {w}".strip()
        if draw.textlength(trial, font=font) <= width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = w
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".,") + "…"
    # Avoid a lonely last word: move words down while both lines still fit.
    while len(lines) == 2 and len(lines[1].split()) < 2 and len(lines[0].split()) > 2:
        first, moved = lines[0].rsplit(" ", 1)
        candidate = f"{moved} {lines[1]}"
        if draw.textlength(candidate, font=font) > width:
            break
        lines = [first, candidate]
    return lines


def make_announcement(title: str, subtitle: str, out_path: str, kit: BrandKit | None = None) -> str:
    """A text graphic in brand colours (no photo): for wins, awards and partnerships."""
    kit = kit or BrandKit()
    img = Image.new("RGB", SIZE, _rgb(kit.primary))
    draw = ImageDraw.Draw(img)
    font, sub = kit.font_at(96), kit.font_at(42)
    lines = _wrap(draw, title, font, SIZE[0] - 160, max_lines=4)
    y = (SIZE[1] - len(lines) * 112) // 2 - 40
    for line in lines:
        draw.text((80, y), line, font=font, fill=_rgb(kit.text))
        y += 112
    draw.text((80, y + 40), subtitle, font=sub, fill=_rgb(kit.text))
    if kit.logo and os.path.exists(kit.logo):
        logo = Image.open(kit.logo).convert("RGBA")
        logo.thumbnail((200, 200))
        img.paste(logo, (80, 80), logo)
    img.save(out_path, "JPEG", quality=92)
    return out_path


def make_cover(photo_path: str, title: str, subtitle: str, out_path: str, kit: BrandKit | None = None) -> str:
    kit = kit or BrandKit()
    img = ImageOps.fit(Image.open(photo_path).convert("RGB"), SIZE, method=Image.LANCZOS)
    band_h = 330
    overlay = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rectangle([0, SIZE[1] - band_h, SIZE[0], SIZE[1]], fill=(*_rgb(kit.primary), 225))
    img = Image.alpha_composite(img.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(img)
    title_font, sub_font = kit.font_at(74), kit.font_at(38)
    y = SIZE[1] - band_h + 52
    for line in _wrap(draw, title, title_font, SIZE[0] - 128):
        draw.text((64, y), line, font=title_font, fill=_rgb(kit.text))
        y += 88
    draw.text((64, SIZE[1] - 82), subtitle, font=sub_font, fill=_rgb(kit.text))
    if kit.logo and os.path.exists(kit.logo):
        logo = Image.open(kit.logo).convert("RGBA")
        logo.thumbnail((180, 180))
        img.alpha_composite(logo, (SIZE[0] - logo.width - 48, 48))
    img.convert("RGB").save(out_path, "JPEG", quality=90)
    return out_path
