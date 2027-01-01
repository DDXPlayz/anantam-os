"""Think before designing: every studio post starts from an idea of its own, and the idea picks the design
(ADR-0032).

The model is asked to work out what the request is really after, think of several different ideas, choose one and name
the structure it needs, and only then to write the picture's words and the caption together. What comes back is
checked here, not judged: a person still decides. With no model free, `guess` picks a structure from the type of post
by rules and the draft says that no idea was thought up, so a template is never passed off as one and never picked at
random.

The design pack (2.0 and newer) has the same step for people who use it directly: pipeline/plans.py.
"""
from __future__ import annotations

import json
import re

# type of post: (the words in a brief that give it away, what it must do, where its ideas come from,
# the structures that suit it)
KINDS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "invite": (r"invit\w*|come (?:to|along|and)|join us (?:at|on|for)|rsvp|open day|you'?re welcome",
               "make one person feel expected, and say when, where and how to say yes",
               "things people are handed: a pass, a saved seat, a letter with their name on it",
               ("pass", "message", "notice")),
    "thank you": (r"thank\w*|grateful|gratitude", "make the person thanked want to keep it",
                  "something specific they did, and a thing people keep", ("message", "symbol")),
    "call to join": (r"volunteers?|apply|applications?|sign up|register|recruit\w*|join (?:us|the team)|hiring",
                     "make somebody see themselves in it, then give the one next step",
                     "the gap they would fill: the empty chair, the blank on the list", ("notice", "pass", "message")),
    "greeting": (r"new year|diwali|holi|eid|christmas|republic day|independence day|\w+ day wishes|happy \w+|festival",
                 "mark the day in a way only this organisation could",
                 "what the day really changes, and where that meets what the organisation is or its name means; "
                 "not fireworks",
                 ("before-turn-after", "symbol", "message")),
    "result": (r"results?|won|winners?|finished (?:\d|first|second|third)|placed|award\w*",
               "state it, and let the number or the photograph carry it", "what it took, in one object or picture",
               ("proof", "notice")),
    "teaser": (r"teaser|coming soon|something (?:is|big)", "leave one good question open",
               "what can be half shown: torn, covered, cut off", ("symbol", "before-turn-after")),
    "recap": (r"recap|yesterday|last (?:week|session|saturday|sunday)|how it went|looking back",
              "make those who were there feel it and the others wish they had been",
              "the one moment everybody would retell",
              ("proof", "gathering")),
    "announcement": (r"announc\w*|launch\w*|open(?:s|ing)?|start(?:s|ing)?|back|return\w*|new",
                     "be understood in one second by somebody who knows nothing",
                     "what is different from yesterday, and the object that difference leaves behind",
                     ("notice", "before-turn-after", "symbol")),
    "story": (r"", "tell one true thing about one thing", "a small detail that stands for the whole",
              ("proof", "message", "symbol")),
}
# structure: (when an idea wants it, the ready-made designs that carry it, best first)
FRAMEWORKS: dict[str, tuple[str, tuple[str, ...]]] = {
    "before-turn-after": ("one thing ends and another begins", ("turn",)),
    "pass": ("somebody is being let in", ("pass",)),
    "message": ("somebody is being spoken to", ("letter", "tag")),
    "notice": ("people must know and act", ("notice", "page")),
    "proof": ("something was done and a photograph shows it", ("torn", "strips", "arch", "column", "poster")),
    "gathering": ("many people or moments make the point", ("table", "film")),
    "symbol": ("one object or sign says it all; best drawn by the AI designer", ("mix",)),
}
NEEDS = {"torn": 1, "strips": 1, "arch": 1, "column": 1, "poster": 1, "table": 3, "film": 3}            # photographs
WORDS_ONLY = ("turn", "pass")                       # designs with no photograph in them, drawn only when a plan asks
LIMIT = 300

THINK = "\n".join([
    "THINK FIRST. Do not start from a layout, and do not repeat the request back. Its words show what is wanted: they "
    "are not copy to reuse, and an example in it is not the idea. Unless it says the words are exact, find better "
    "ones. Work in this order:",
    "1. kind: which type of post this is, and so what it must do:",
    *(f"   - {k}: {job}. Look for ideas in: {look}. Usual framework: {', '.join(fw)}"
      for k, (_, job, look, fw) in KINDS.items()),
    "2. reading: what the request is really after. Who sees this, and what should they feel or do?",
    "3. ideas: at least three that are really different (another object or angle, not another colour), each with what "
    "it looks like. Go past the first one: everybody has the first one.",
    "4. chosen and why: the one only this organisation could post.",
    "5. framework, the structure the idea needs: " + "; ".join(f"{k} ({v[0]})" for k, v in FRAMEWORKS.items()) + ".",
    "   For before-turn-after also give before and after, at most 12 characters each: the old thing and the new one.",
    "6. Only then the words. The headline carries the idea. The caption adds what the picture cannot say and never "
    "opens by repeating it. Ideas follow the same rules as the words: nothing invented, no child named or described.",
])
SHAPE = ('{"kind": "...", "reading": "...", "ideas": ["...", "...", "..."], "chosen": "...", "why": "...", '
         '"framework": "...", "before": "", "after": ""}')


def _plain(text) -> str:
    return re.sub(r"[^\w]+", " ", str(text or "").lower()).strip()


def check(got) -> dict | None:
    """A model's plan, tidied, or None when the thinking wasn't really done."""
    if not isinstance(got, dict):
        return None
    line = lambda k: re.sub(r"\s+", " ", str(got.get(k) or "")).strip()[:LIMIT]                    # noqa: E731
    raw = got.get("ideas")
    ideas = list({_plain(i): re.sub(r"\s+", " ", str(i)).strip()[:LIMIT] for i in (raw if isinstance(raw, list) else [])
                  if _plain(i)}.values())[:6]
    plan = {k: line(k) for k in ("kind", "reading", "chosen", "why", "framework", "before", "after")}
    plan["kind"], plan["framework"] = plan["kind"].lower(), plan["framework"].lower()
    if len(ideas) < 3 or not plan["chosen"] or not plan["why"] or plan["framework"] not in FRAMEWORKS:
        return None
    if plan["framework"] != "before-turn-after":
        plan["before"] = plan["after"] = ""
    elif not (0 < len(plan["before"]) <= 12 and 0 < len(plan["after"]) <= 12):
        return None
    return {**plan, "kind": plan["kind"] if plan["kind"] in KINDS else "story", "ideas": ideas, "by_rules": False}


def take_out(text: str) -> tuple[dict | None, str]:
    """(the plan in a "PLAN: {...}" section, the text without it)."""
    m = re.search(r"^PLAN:\s*", text or "", re.M)
    if m is None:
        return None, text or ""
    try:
        got, end = json.JSONDecoder(strict=False).raw_decode(text, m.end())
    except ValueError:
        return None, text[:m.start()] + re.sub(r"\A.*?(?=^[A-Z]+:)", "", text[m.end():], flags=re.S | re.M)
    return check(got), text[:m.start()] + text[end:]


def guess(brief: str, photos: int) -> dict:
    """No model was free: the type of post by its words, and a structure that suits it. No idea is claimed."""
    kind = next((k for k, v in KINDS.items() if v[0] and re.search(rf"\b(?:{v[0]})\b", brief or "", re.I)), "story")
    fits = [f for f in KINDS[kind][3] if f not in ("before-turn-after", "symbol")]
    framework = next((f for f in fits if any(NEEDS.get(x, 0) <= photos for x in FRAMEWORKS[f][1])), "notice")
    return {"kind": kind, "reading": "", "ideas": [], "chosen": "", "why": "", "framework": framework, "before": "",
            "after": "", "by_rules": True}


def design(plan: dict, photos: int, known: list[str], avoid: list[str]) -> str:
    """The ready-made design that carries this plan, or "" when this pack has none for it."""
    can = [x for x in FRAMEWORKS[plan["framework"]][1] if x in known and NEEDS.get(x, 0) <= photos
           and not (photos and x in WORDS_ONLY)]
    return next((x for x in can if x not in avoid), can[0] if can else "")


def said(plan: dict) -> dict:
    """What the person is told about the thinking, as one of the draft's checks."""
    if plan["by_rules"]:
        return {"level": "look", "about": "idea", "says": "No idea was thought up for this one: no writing model was "
                f"free. The design is the usual kind for this type of post ({plan['kind']})."}
    others = [i for i in plan["ideas"] if _plain(i) != _plain(plan["chosen"])][:3]
    return {"level": "ok", "about": "idea", "says": f"The idea: {plan['chosen']} Why: {plan['why']}"
            + (f" Also thought of: {'; '.join(others)}" if others else "")}


def brief_lines(plan: dict) -> list[str]:
    """The plan for the AI designer, which may still beat it."""
    if plan["by_rules"]:
        return [f"Type of post: {plan['kind']}. No idea yet: think of your own."]
    return [f"Type of post: {plan['kind']}. What it is really after: {plan['reading']}",
            f"The idea: {plan['chosen']} ({plan['why']})", f"Framework: {plan['framework']}"]
