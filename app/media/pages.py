"""Reads the text on a photographed or scanned page, on this computer (ADR-0024).

The page never leaves the machine: RapidOCR's models come with the package (nothing is downloaded, nothing is asked
online), and a PDF that already holds text is simply opened. Printed English reads well. Handwriting and Hindi do not:
for those the photo goes to the local vision model when one is set up (the route that may see children's data), and
otherwise the answer says that the reading is unsure instead of passing off guesses as text.
"""

from __future__ import annotations

import base64
import io
import re
import statistics
import threading
import time
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageOps

from app.core.facts import Sensitivity
from app.router.policy import CallResult, Priority
from app.studio.analyse import IMAGE_EXT, shrink  # importing it also lets PIL open iPhone (HEIC) photos

MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 80_000_000
MAX_SIDE = 2600  # enough for A4 small print; larger only makes it slower
MAX_PAGES = 20
BUDGET_SECONDS = 40.0  # everyone else's messages wait while a page is read
SURE = 0.85  # below this the reading is called unsure
MARK = "--- what it says ---"  # screens speak only what comes before this line
ASK = (
    "Copy out all the text on this page exactly as written, line by line, in its own language. Write [?] for a word "
    "you can't read. Do not translate, explain, or add anything. If there is no text, reply: NO TEXT"
)

_engine = None
_lock = threading.Lock()  # neither library may be used from two threads at once


@dataclass
class Page:
    text: str = ""
    pages: int = 1  # pages read
    of: int = 1  # pages in the file
    sure: float = 1.0  # 0..1
    how: str = "scan"  # "scan", "file" (the text was in the PDF) or "vision"
    problem: str = ""  # said to the person instead of any text


def available() -> bool:
    """Is the reader installed? (An update may not have run `pip install -r requirements.txt` yet.)"""
    import importlib.util

    return all(importlib.util.find_spec(m) is not None for m in ("rapidocr", "onnxruntime"))


def _ocr():
    global _engine
    if _engine is None:
        from rapidocr import RapidOCR

        _engine = RapidOCR(params={"Global.log_level": "error", "Global.use_cls": False})
    return _engine


def is_page_file(name: str) -> bool:
    low = name.lower()
    return low.endswith(".pdf") or any(low.endswith(e) for e in IMAGE_EXT)


# -- putting the pieces back into lines ---------------------------------------------------------------
def lines_of(boxes, texts) -> list[str]:
    """Pieces on the same line joined left to right, even when the page was photographed at an angle."""
    if not len(texts):
        return []
    slopes, items = [], []
    for b in boxes:
        dx, dy = float(b[1][0] - b[0][0]), float(b[1][1] - b[0][1])
        if dx > 60:
            slopes.append(dy / dx)
    slope = statistics.median(slopes) if slopes else 0.0
    for b, t in zip(boxes, texts, strict=True):
        x, y = float(b[:, 0].mean()), float(b[:, 1].mean())
        height = float(np.hypot(b[3][0] - b[0][0], b[3][1] - b[0][1]))
        items.append((y - slope * x, float(b[:, 0].min()), height, str(t).strip()))
    items.sort()
    rows: list[list] = []
    for it in items:
        row = rows[-1] if rows else None
        if row and abs(it[0] - statistics.mean(r[0] for r in row)) < 0.5 * min(it[2], row[0][2]):
            row.append(it)
        else:
            rows.append([it])
    return ["   ".join(r[3] for r in sorted(row, key=lambda r: r[1]) if r[3]) for row in rows]


def _pass(img: Image.Image) -> tuple[list[str], float, int]:
    """(lines, how sure, letters) for one way up."""
    out = _ocr()(np.asarray(img)[:, :, ::-1].copy())
    if out.txts is None or out.boxes is None or not len(out.txts):
        return [], 0.0, 0
    size = [max(1, len(t)) for t in out.txts]
    sure = sum(s * n for s, n in zip(out.scores, size, strict=True)) / sum(size)
    boxes = np.asarray(out.boxes)
    wide = np.hypot(*(boxes[:, 1] - boxes[:, 0]).T)
    tall = np.hypot(*(boxes[:, 3] - boxes[:, 0]).T)
    if sum(n for n, w, h in zip(size, wide, tall, strict=True) if h > 1.5 * w) > 0.5 * sum(size):
        sure *= 0.5  # lines running up the page: it is on its side, so another way up reads better
    return lines_of(boxes, out.txts), float(sure), sum(size)


def scan(img: Image.Image) -> tuple[list[str], float]:
    """The text of an image, whichever way up it was photographed."""
    best = _pass(img)
    if best[1] < SURE:
        for turn in (180, 90, 270):
            got = _pass(img.rotate(turn, expand=True))
            if got[1] * got[2] > best[1] * best[2]:
                best = got
            if got[1] >= 0.93 and got[2] > 20:
                break
    return best[0], best[1]


# -- a file in, text out --------------------------------------------------------------------------------
def _vision(router, img: Image.Image) -> str:
    """The local vision model's reading: handwriting and Hindi. PARTICIPANT data, so only a route on our own machine."""
    if router is None or not router.candidates("vision", Sensitivity.PARTICIPANT, Priority.INTERACTIVE):
        return ""
    buf = io.BytesIO()
    shrink(img, 1600).save(buf, "JPEG", quality=88)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    res = router.call(
        "vision",
        Sensitivity.PARTICIPANT,
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": ASK}, {"type": "image_url", "image_url": {"url": url}}],
                }
            ],
            "max_tokens": 1500,
        },
        priority=Priority.INTERACTIVE,
    )
    out = res.output if isinstance(res, CallResult) and isinstance(res.output, str) else ""
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
    return "" if out.upper().startswith("NO TEXT") else out


def _image(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > MAX_PIXELS:
        raise ValueError("too large")
    return shrink(ImageOps.exif_transpose(img).convert("RGB"), MAX_SIDE)


def _read_image(img: Image.Image, router) -> tuple[str, float, str]:
    lines, sure = scan(img) if available() else ([], 0.0)
    if sure < SURE:
        seen = _vision(router, img)
        if seen:
            return seen, 0.8, "vision"
    return "\n".join(lines), sure, "scan"


def _read_pdf(data: bytes, router) -> Page:
    import pypdfium2 as pdfium

    started, parts, sures, hows, read = time.monotonic(), [], [], set(), 0
    pdf = pdfium.PdfDocument(data)
    try:
        total = len(pdf)
        for i in range(min(total, MAX_PAGES)):
            if read and time.monotonic() - started > BUDGET_SECONDS:
                break
            page = pdf[i]
            text = page.get_textpage().get_text_bounded().replace("\r\n", "\n").strip()
            if len(re.sub(r"\W", "", text)) >= 15:
                hows.add("file")
            else:
                w, h = page.get_size()
                scale = min(200 / 72, MAX_SIDE / max(w, h, 1))
                img = page.render(scale=scale).to_pil().convert("RGB")
                got, sure, how = _read_image(img, router)
                if len(got) > len(text):
                    text = got
                    sures.append(sure)
                    hows.add(how)
            read += 1
            if text:
                parts.append((i + 1, text))
    finally:
        pdf.close()
    body = parts[0][1] if len(parts) == 1 else "\n\n".join(f"[page {n}]\n{t}" for n, t in parts)
    return Page(body, read, total, min(sures, default=1.0), "file" if hows == {"file"} else "scan")


def read(data: bytes, name: str = "", router=None) -> Page:
    """Everything the page says, or why it can't be read. Never raises for a bad file."""
    if len(data) > MAX_BYTES:
        return Page(problem="That file is over 20 MB. Send a smaller photo or fewer pages.")
    is_pdf = data[:1024].lstrip().startswith(b"%PDF") or name.lower().endswith(".pdf")
    try:
        with _lock:
            if is_pdf:
                page = _read_pdf(data, router)
            else:
                text, sure, how = _read_image(_image(data), router)
                page = Page(text, sure=sure, how=how)
    except ImportError:
        return Page(
            problem="The page reader isn't installed on this computer yet. Run Install-Arthur again, or "
            "'pip install -r requirements.txt'."
        )
    except Exception as exc:  # a damaged, locked or strange file, never a crash
        why = (
            "It may need a password."
            if is_pdf and "password" in str(exc).lower()
            else "Try sending it again, or as a photo."
        )
        return Page(problem=f"I couldn't open that {'PDF' if is_pdf else 'picture'}. {why}")
    if len(re.sub(r"\W", "", page.text)) < 3:
        page.text = ""
        page.problem = (
            "I can't find any text I can read there. A flat, well-lit photo from straight above works best."
            if available()
            else "The page reader isn't installed on this computer yet. Run Install-Arthur "
            "again, or 'pip install -r requirements.txt'."
        )
    return page


# -- what kind of page is it -------------------------------------------------------------------------------
CHILDREN = re.compile(
    r"\battendance\b|\broll\s*(?:no|number)\b|\badmission\s*(?:no|number)\b|\bguardian|"
    r"\b(?:father|mother|parent)(?:'?s)?\s*(?:name|sign|phone|contact)|\bdate of birth\b|\bd\.?o\.?b\b|"
    r"\bconsent form\b|\bname of (?:the )?(?:student|child)|\bstudent(?:'?s)? name|उपस्थिति|अभिभावक",
    re.I,
)
NAME_LINE = re.compile(r"(?:\d{1,3}[.)]?\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z.]*){1,2}(?:\s+[\dA-Z/]{1,6})?")


def about_children(text: str) -> bool:
    """Is this a list of children (attendance, consent, admissions)? Then its text never goes to an online AI either."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    names = sum(bool(NAME_LINE.fullmatch(re.sub(r"\s+", " ", ln))) for ln in lines)
    return bool(CHILDREN.search(text)) or (names >= 5 and names >= 0.5 * len(lines))
