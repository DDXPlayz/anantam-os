"""What departments hand each other: written by Claude in a fixed form, read back as data, never passed on as chat.

  strategy plan   one goal turned into the pieces each department needs (audience, message, first post, press angle)
  press angles    three story ideas with who might run them, and a press note with gaps where a fact is missing
  letter          one email to one organisation or person

Each parser returns None when the answer can't be used, so a half-answer is asked for again instead of passed on.
"""

from __future__ import annotations

import re

from app.departments.goal_steps import parse_steps

PLAN_AUDIENCES = ("csr", "foundation", "school", "institute", "ngo", "brand", "media")

PLAN = """You are the strategist of {org}, {about}. Turn the founder's goal into a short plan that the social, PR,
partnerships and outreach departments will each carry out.
Use ONLY facts in the context. Never invent numbers, partners, results or events. Never plan, schedule or change
sessions or programmes: those are the founder's. Everything must be doable by a small student team with free tools.
Follow every standing preference in the context.
Reply in exactly this format, plain text:
AUDIENCE: <who we want to reach, one line>
MESSAGE: <the one idea they should remember, one line>
WHY: <why this will work now, grounded in the context, one or two sentences>
THEMES:
- <up to 3 content themes>
FIRST POST: <the topic of the first social post, one line, no numbers unless they are in the context>
PRESS ANGLE: <the story a journalist would care about, one line>
WRITE TO: <the one kind of organisation to contact: {audiences}>
ASK: <what we ask them for, one line>
MEASURE:
- <up to 3 things to count>"""

ANGLES = """You are the PR writer for {org}, {about}. Find the stories in this topic that journalists would run.
Use ONLY facts in the context. Where a fact is missing put it in [brackets] for a person to fill in. Never invent
numbers, quotes, partners, places or outcomes, never name a child, and never name a real journalist or outlet: say
what kind of outlet instead. Follow every standing preference in the context.
Reply in exactly this format, plain text:
ANGLE 1: <headline> | <why it is news> | <kind of outlet>
ANGLE 2: <headline> | <why it is news> | <kind of outlet>
ANGLE 3: <headline> | <why it is news> | <kind of outlet>
PRESS NOTE:
<at most 150 words, about the first angle>"""

LETTER = """Write one email from {org}, {about}, to {to}.
Purpose, in the founder's words: {purpose}
Under 140 words, warm, specific and human. Use ONLY facts in the purpose and the context; where a fact is missing put
it in [brackets]. Never invent numbers, dates, promises or a shared history. Follow every standing preference in the
context. Plain text, signed "{signoff}".
Reply in exactly this format:
SUBJECT: <subject>
BODY:
<the email>"""


def sections(text: str, names: tuple[str, ...]) -> dict[str, str]:
    """ "NAME: value" blocks, by name. Tolerates **bold** labels, which models add."""
    pat = re.compile(r"^[ \t]*\**(" + "|".join(re.escape(n) for n in names) + r")\**[ \t]*:\**[ \t]*", re.M | re.I)
    marks = list(pat.finditer(text or ""))
    out: dict[str, str] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out.setdefault(m.group(1).upper(), text[m.end() : end].strip())
    return out


def bullets(text: str, most: int = 3) -> list[str]:
    return [ln.strip(" -*•\t") for ln in (text or "").splitlines() if ln.strip(" -*•\t")][:most]


def parse_plan(text: str) -> dict | None:
    s = sections(
        text,
        ("AUDIENCE", "MESSAGE", "WHY", "THEMES", "FIRST POST", "PRESS ANGLE", "WRITE TO", "ASK", "MEASURE", "STEPS"),
    )
    s = {k: "" if re.fullmatch(r"\W*(?:none|n/?a)?\W*", v, re.I) else v for k, v in s.items()}
    steps = parse_steps(s.get("STEPS", ""))
    kind = next((a for a in PLAN_AUDIENCES if re.search(rf"\b{a}s?\b", s.get("WRITE TO", "").lower())), "")
    need = {"AUDIENCE", "MESSAGE"}
    if not steps:
        need |= {"FIRST POST", "PRESS ANGLE", "ASK"}
    else:  # only what the chosen steps will use
        need |= {k for step, k in (("post", "FIRST POST"), ("press", "PRESS ANGLE"), ("email", "ASK")) if step in steps}
    contacts = not steps or "partners" in steps or "email" in steps
    if not all(s.get(k) for k in need) or (contacts and not kind):
        return None
    one = {
        k: " ".join(s.get(k, "").split())[:400]
        for k in ("AUDIENCE", "MESSAGE", "WHY", "FIRST POST", "PRESS ANGLE", "ASK")
    }
    return {
        "audience": one["AUDIENCE"],
        "message": one["MESSAGE"],
        "why": one["WHY"],
        "themes": bullets(s.get("THEMES", "")),
        "first_post": one["FIRST POST"],
        "press_angle": one["PRESS ANGLE"],
        "write_to": kind,
        "ask": one["ASK"],
        "measure": bullets(s.get("MEASURE", "")),
        "steps": steps,
    }


def plan_text(p: dict) -> str:
    lines = [f"Who: {p['audience']}", f"What they should remember: {p['message']}"]
    if p.get("why"):
        lines.append(f"Why now: {p['why']}")
    if p.get("themes"):
        lines.append("Themes: " + "; ".join(p["themes"]))
    if p.get("first_post"):
        lines.append(f"First post: {p['first_post']}")
    if p.get("press_angle"):
        lines.append(f"For the press: {p['press_angle']}")
    if p.get("write_to"):
        lines.append(f"Write to: {p['write_to']}" + (f" ({p['ask']})" if p.get("ask") else ""))
    if p.get("measure"):
        lines.append("We count: " + "; ".join(p["measure"]))
    return "\n".join(lines)


def parse_angles(text: str) -> dict | None:
    s = sections(text, ("ANGLE 1", "ANGLE 2", "ANGLE 3", "PRESS NOTE"))
    angles = []
    for i in (1, 2, 3):
        parts = [p.strip() for p in s.get(f"ANGLE {i}", "").split("|")]
        if len(parts) >= 3 and all(parts[:3]):
            angles.append({"headline": parts[0][:160], "why": parts[1][:240], "outlet": parts[2][:120]})
    note = s.get("PRESS NOTE", "")
    return {"angles": angles, "press_note": note[:2000]} if angles and len(note) > 40 else None


def angles_text(a: dict) -> str:
    return (
        "\n".join(
            f"{i}. {x['headline']}\n   Why it's news: {x['why']}\n   For: {x['outlet']}"
            for i, x in enumerate(a["angles"], 1)
        )
        + f"\n\nPress note, for you to check:\n{a['press_note']}"
    )


def parse_letter(text: str) -> dict | None:
    s = sections(text, ("SUBJECT", "BODY"))
    subject, body = " ".join(s.get("SUBJECT", "").split())[:150], s.get("BODY", "")
    return {"subject": subject, "body": body[:4000]} if subject and len(body) > 30 else None
