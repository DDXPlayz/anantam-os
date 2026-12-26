"""Meeting transcripts sent as files (Google Meet's transcript, Tactiq exports): text out of .txt, .vtt, .srt, .docx.

Speaker labels are kept, timestamps and cue numbers dropped. Nothing leaves the server for this step.
"""
from __future__ import annotations

import io
import re
import zipfile

TIMESTAMP = re.compile(r"^\s*(\d+\s*$|\d{1,2}:\d{2}(:\d{2})?([.,]\d+)?\s*(-->.*)?$|WEBVTT.*$|NOTE\b.*$)")
MAX_CHARS = 60000


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml)


def transcript_text(data: bytes, filename: str = "") -> str | None:
    name = filename.lower()
    try:
        if name.endswith(".docx") or data[:2] == b"PK":
            text = _docx_text(data)
        else:
            text = data.decode("utf-8-sig", "replace")
    except (zipfile.BadZipFile, KeyError, ValueError):
        return None
    lines = [ln.strip() for ln in text.splitlines()]
    kept = [ln for ln in lines if ln and not TIMESTAMP.match(ln)]
    out = "\n".join(kept).strip()
    return out[:MAX_CHARS] if len(out) >= 30 else None
