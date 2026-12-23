"""Words for a photo from a vision model on Anantam's own machine. Optional: without one, the measurements decide.

Photos can show children, so the call is always PARTICIPANT data: the router can only pick a local route (Ollama on
the founder's PC), whatever the settings say.
"""
from __future__ import annotations

import base64
import io
import json
import re

from PIL import Image

from app.core.facts import Sensitivity
from app.router.policy import CallResult, Priority
from app.studio.analyse import shrink

CATEGORIES = ("workshop", "building", "race", "car", "group photo", "portrait", "ceremony", "talk", "venue",
              "detail", "behind the scenes", "food", "travel", "certificate", "other")
ASK = """Look at this photo from a student organisation's event. Reply with JSON only:
{"category": one of CATEGORIES,
 "description": one plain sentence saying what is happening, no names, no guesses about who anyone is,
 "tags": 3 to 6 short lowercase words for things visible in the photo,
 "useful": 0 to 10, how good this is for a social media post (clear subject, a real moment, nothing awkward),
 "problem": "" or a few words if it is an accidental, awkward or private picture that should not be used}
Do not describe anyone's body, race, religion or health. Do not read out names or numbers.""".replace(
    "CATEGORIES", str(list(CATEGORIES)))


class Vision:
    def __init__(self, router) -> None:
        self.router = router
        self.last_error = ""

    @property
    def available(self) -> bool:
        return self.router is not None and bool(
            self.router.candidates("vision", Sensitivity.PARTICIPANT, Priority.BATCH))

    def describe(self, img: Image.Image) -> dict | None:
        if not self.available:
            return None
        buf = io.BytesIO()
        shrink(img, 896).save(buf, "JPEG", quality=85)
        url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        res = self.router.call("vision", Sensitivity.PARTICIPANT, {"messages": [{"role": "user", "content": [
            {"type": "text", "text": ASK}, {"type": "image_url", "image_url": {"url": url}}]}],
            "max_tokens": 400}, priority=Priority.BATCH)
        if not isinstance(res, CallResult):
            self.last_error = getattr(res, "reason", "no answer")
            return None
        got = parse(res.output)
        self.last_error = "" if got else "the vision model's answer could not be read"
        return got


def parse(text) -> dict | None:
    m = re.search(r"\{.*\}", re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S), re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    cat = str(d.get("category", "")).lower().strip()
    tags = d.get("tags") if isinstance(d.get("tags"), list) else []
    try:
        useful = min(10.0, max(0.0, float(d.get("useful", 5))))
    except (TypeError, ValueError):
        useful = 5.0
    return {"category": cat if cat in CATEGORIES else "other",
            "description": re.sub(r"\s+", " ", str(d.get("description") or "")).strip()[:240],
            "tags": list(dict.fromkeys(re.sub(r"[^\w -]", "", str(t).lower()).strip()[:24] for t in tags if t))[:6],
            "useful": useful, "problem": str(d.get("problem") or "").strip()[:80]}
