"""Choosing photos for a post, and handing them to the design pipeline in the shape its photo_intake contract asks for.

The best set is not the ten highest scores: ten shots of the same bench are one photo. Each pick is weighed against
what is already picked, and every photo left out says why, so a person can overrule it.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from app.studio.analyse import distance
from app.studio.library import Library

STOP = {"the", "and", "for", "with", "our", "from", "this", "that", "about", "post", "photo", "photos", "make", "some",
        "all", "are", "was", "were", "have", "has", "new", "day", "into", "over", "team", "anantam"}


def words_of(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]{3,}", (text or "").lower()) if w not in STOP}


def choose(lib: Library, *, brief: str = "", event: str | None = None, count: int = 6, avoid: set[str] = frozenset(),
           min_edge: int = 1000) -> dict:
    """{"selected": [photo], "left_out": [{"id", "why"}]}"""
    pool, _ = lib.find(status="kept", event=event, kind="image", sort="best", limit=600)
    wanted = words_of(brief)
    names = {e["id"]: e["name"] for e in lib.events()}
    left, ranked = [], []
    for p in pool:
        if p["id"] in avoid:
            continue
        if p["category"] in ("document", "screenshot", "certificate"):
            left.append({"id": p["id"], "why": "a document, not a photo"})
            continue
        if max(p["width"], p["height"]) < min_edge and not p["favourite"]:
            left.append({"id": p["id"], "why": "too small for a full post"})
            continue
        about = words_of(" ".join([names.get(p["event"], ""), p["caption"], p["category"], *p["tags"], *p["people"]]))
        match = len(wanted & about)
        ranked.append((p["score"] + 14 * min(match, 4) + 15 * p["favourite"] - 18 * min(p["used"], 3), p, match))
    if wanted and event is None and any(m for _, _, m in ranked):
        left += [{"id": p["id"], "why": "nothing to do with this post"} for _, p, m in ranked if not m][:40]
        ranked = [r for r in ranked if r[2]]
    chosen: list[dict] = []
    while ranked and len(chosen) < count:
        def worth(r) -> float:
            value, p = r[0], r[1]
            for c in chosen:
                d = distance(int(p["phash"], 16), int(c["phash"], 16))
                value -= 45 if d <= 10 else 18 if d <= 16 else 0
                value -= 7 if p["category"] == c["category"] else 0
            return value
        best = max(ranked, key=worth)
        ranked.remove(best)
        chosen.append(best[1])
    for _, p, _ in ranked[:40]:
        near = next((c for c in chosen if distance(int(p["phash"], 16), int(c["phash"], 16)) <= 12), None)
        left.append({"id": p["id"], "why": "too close to one already picked" if near else
                     "used before" if p["used"] else "others scored higher"})
    return {"selected": chosen, "left_out": left}


def contract(lib: Library, photo: dict, *, cleared: bool, ref: str) -> dict:
    """One asset as the pipeline's adapters/photo_intake.md describes it. Never names anyone: only how many people."""
    ev = lib.event(photo["event"])
    faces = photo["faces"] or 0
    return {"ref": ref, "sha256": photo["sha"], "captured_on": (photo["taken"] or "")[:10] or None,
            "event": ev["name"] if ev else None, "activity": photo["category"], "subjects": photo["tags"],
            "description": photo["caption"], "identifiable_people": faces if cleared else 0,
            "shows_minor": bool(faces) and cleared, "consent_cleared": bool(cleared) or not faces,
            "faces_blurred": bool(faces) and not cleared,
            "quality": {"long_edge_px": max(photo["width"], photo["height"]), "sharpness": photo["look"].get("sharp"),
                        "exposure": photo["look"].get("light"), "score": photo["score"]},
            "duplicate_of": photo["same_as"], "source": photo["source"] or "library"}


def cleared_by(photo: dict, event: dict | None, consents: dict, scope: str = "social") -> str | None:
    """The gate's consent record that lets this photo show faces, or None. Unknown is never treated as yes."""
    ids = [f"class:photo-{photo['id']}"]
    if event:
        ids.append(consent_key(event))
    for cid in ids:
        c = consents.get(cid)
        if c is not None and scope in c.scopes:
            return cid
    return None


def consent_key(event: dict) -> str:
    return "class:" + (event["activity"].split(":", 1)[1] if event.get("activity") else f"event-{event['id']}")


Chooser = Callable[..., dict]
