"""Think before designing: every studio post starts from an idea of its own, and the idea picks the design
(ADR-0032).

The model is asked to work out what the request is really after, think of several different ideas, choose one and name
the structure it needs, and only then to write the picture's words and the caption together. What comes back is
checked here, not judged: a person still decides. With no model free, `guess` picks a structure from the type of post
by rules and the draft says that no idea was thought up, so a template is never passed off as one and never picked at
random.

Whoever thought of an idea is the last to see what is wrong with it. So a critic who is not told the reasons attacks it
at least twice, and what it finds is fixed before anything is drawn (`attack`). A plan also ranks the messages in the
request; one that ends up small gets a post of its own a day or more later (app/wiring_follow_ups.py).

The design pack (2.1 and newer) has the same step for people who use it directly: pipeline/plans.py.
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
ROUNDS, MOST_ROUNDS = 2, 3
SMALL = ("small", "left out")

THINK = "\n".join([
    "THINK FIRST. Do not start from a layout, and do not repeat the request back. Its words show what is wanted: they "
    "are not copy to reuse, and an example in it is not the idea. Unless it says the words are exact, find better "
    "ones. Work in this order:",
    "1. kind: which type of post this is, and so what it must do:",
    *(f"   - {k}: {job}. Look for ideas in: {look}. Usual framework: {', '.join(fw)}"
      for k, (_, job, look, fw) in KINDS.items()),
    "2. reading: what the request is really after. Who sees this, and what should they feel or do?",
    "   messages: every message the request holds. Exactly one is main, and the headline and the picture must give "
    "that one. "
    "Mark the others equal, small or left out.",
    "3. ideas: at least three that are really different (another object or angle, not another colour), each with what "
    "it looks like. Go past the first one: everybody has the first one.",
    "4. chosen and why: the one only this organisation could post.",
    "5. framework, the structure the idea needs: " + "; ".join(f"{k} ({v[0]})" for k, v in FRAMEWORKS.items()) + ".",
    "   For before-turn-after also give before and after, at most 12 characters each: the old thing and the new one.",
    "   follow_up: when a message is small or left out, the post that makes it the main one: the message, in_days (1 "
    "to 3) "
    "and why. Otherwise null.",
    "6. Only then the words. The headline carries the idea. The caption adds what the picture cannot say and never "
    "opens by repeating it. Ideas follow the same rules as the words: nothing invented, no child named or described.",
])
SHAPE = ('{"kind": "...", "reading": "...", "ideas": ["...", "...", "..."], "chosen": "...", "why": "...", '
         '"framework": "...", "before": "", "after": "", '
         '"messages": [{"say": "...", "size": "main|equal|small|left out"}], "follow_up": null}')

QUESTIONS = "\n".join([
    "- A stranger sees it for one second. What do they think it is about? If that is not the main message, or they "
    "would ask "
    "\"what do you mean?\", it fails however clever it is.",
    "- Who or what is each person, object and word in it, and why is it there? A \"you\", a question or a call to act "
    "needs a "
    "reason the post itself gives.",
    "- Does the object fit the message without an explanation?",
    "- Is the biggest thing the main message, or the clever part of the idea?",
    "- What else could it mean? Look for the unkind, the silly and the opposite reading.",
    "- Does it make the organisation look worth joining, or does the joke cost it something?",
    "- Could another organisation post it unchanged?",
    "- Read without the picture, does the caption still say something, and give a reason for whatever it asks?",
])
CRITIC = """You are a hard, fair critic of social posts. You did not make this one. You see it for the first time.
First say what a stranger would think it is about, from what is on the picture alone. Then go through these:
{questions}

Only real problems count, each in one plain sentence. Don't ask for facts that aren't in the brief.
Reply with JSON only:
{{"reads_as": "...", "problems": ["..."], "verdict": "keep, fix or drop"}}"""
# For a writer who answers once, later, with nobody here to argue with it (the Claude lane).
ALONE = f"""

BEFORE YOU ANSWER, attack the idea and the words yourself, at least {ROUNDS} times, as somebody who has not seen your
reasons:
{QUESTIONS}
Round one always finds something. Fix it, or drop the idea for another, then attack again until nothing is left. Answer
only with what survived, and add to the plan:
"rounds": [{{"reads_as": "...", "problems": ["..."], "verdict": "keep, fix or drop"}}]"""


def _plain(text) -> str:
    return re.sub(r"[^\w]+", " ", str(text or "").lower()).strip()


def check(got) -> dict | None:
    """A model's plan, tidied, or None when the thinking wasn't really done."""
    if not isinstance(got, dict):
        return None
    raw = got.get("ideas")
    ideas = list({_plain(i): re.sub(r"\s+", " ", str(i)).strip()[:LIMIT] for i in (raw if isinstance(raw, list) else [])
                  if _plain(i)}.values())[:6]
    plan = {k: _line(got.get(k)) for k in ("kind", "reading", "chosen", "why", "framework", "before", "after")}
    plan["kind"], plan["framework"] = plan["kind"].lower(), plan["framework"].lower()
    if len(ideas) < 3 or not plan["chosen"] or not plan["why"] or plan["framework"] not in FRAMEWORKS:
        return None
    if plan["framework"] != "before-turn-after":
        plan["before"] = plan["after"] = ""
    elif not (0 < len(plan["before"]) <= 12 and 0 < len(plan["after"]) <= 12):
        return None
    raw = got.get("messages")
    messages = [{"say": _line(m["say"]),
                 "size": m.get("size") if m.get("size") in ("main", "equal", *SMALL) else "equal"}
                for m in (raw if isinstance(raw, list) else []) if isinstance(m, dict) and _plain(m.get("say"))][:5]
    raw = got.get("rounds")
    rounds = [r for r in map(read_round, raw if isinstance(raw, list) else []) if r][:MOST_ROUNDS + 2]
    return {**plan, "kind": plan["kind"] if plan["kind"] in KINDS else "story", "ideas": ideas, "by_rules": False,
            "messages": messages, "follow_up": _follow_up(got.get("follow_up"), messages), "rounds": rounds}


def _line(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:LIMIT]


def _follow_up(got, messages: list[dict]) -> dict | None:
    """The post that makes a small message the main one. Made here when the plan shrank a message and forgot to ask."""
    small = [m["say"] for m in messages if m["size"] in SMALL]
    got = got if isinstance(got, dict) else {}
    message = _line(got.get("message")) or (small[0] if small else "")
    if not message:
        return None
    try:
        days = min(3, max(1, int(got.get("in_days") or 2)))
    except (TypeError, ValueError):
        days = 2
    return {"message": message, "in_days": days, "why": _line(got.get("why")) or "this post keeps it small"}


def read_round(got) -> dict | None:
    """One round of critique, tidied, or None when it isn't one."""
    if not isinstance(got, dict) or not _plain(got.get("reads_as")):
        return None
    raw = got.get("problems")
    problems = [_line(p) for p in (raw if isinstance(raw, list) else []) if _plain(p)][:6]
    drop = str(got.get("verdict") or "").strip().lower() == "drop"
    if drop and not problems:
        problems = ["the critic would drop this idea"]
    return {"reads_as": _line(got["reads_as"]), "problems": problems,
            "verdict": "keep" if not problems else "drop" if drop else "fix"}


def passed(plan: dict) -> bool:
    """Has it been attacked often enough, with nothing left to fix?"""
    rounds = plan.get("rounds") or []
    return len(rounds) >= ROUNDS and not rounds[-1]["problems"]


def shown(plan: dict, words: dict, brief: str) -> str:
    """What the critic is given: what people will see, and what was asked for. Never the reasons."""
    main = [m["say"] for m in plan.get("messages") or [] if m["size"] == "main"]
    return "\n".join([f"ON THE PICTURE: {plan['chosen']}",
                      *(f"{k.upper()}: {words[k]}" for k in ("headline", "second", "detail") if words.get(k)),
                      *([f"CROSSED OUT: {plan['before']}. NEW: {plan['after']}"] if plan["before"] else []),
                      f"CAPTION: {words.get('caption', '')}", "",
                      f"WHAT WAS ASKED FOR: {brief}", *([f"THE MAIN MESSAGE: {main[0]}"] if main else [])])


def attack(judge, rewrite, plan: dict, words: dict, brief: str) -> tuple[dict, dict]:
    """(plan, words) after two or three rounds of critique, each followed by a fix.

    judge(text) -> a round or None; rewrite(rounds, plan, words) -> (plan, words) or None. Either gives None when no
    model is free, and the post then keeps what it has and says how far it got."""
    rounds: list[dict] = []
    while len(rounds) < MOST_ROUNDS:
        said = judge(shown(plan, words, brief) + (
            "\n\nAnother critic found nothing wrong. Look harder before you agree."
            if rounds and not rounds[-1]["problems"]
            else ""))
        if said is None:
            break
        rounds.append(said)
        if not said["problems"]:
            if len(rounds) >= ROUNDS:
                break
            continue
        if len(rounds) == MOST_ROUNDS:
            break
        new = rewrite(rounds, plan, words)
        if new is None:
            break
        plan, words = new
    return {**plan, "rounds": rounds}, words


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
            "after": "", "by_rules": True, "messages": [], "follow_up": None, "rounds": []}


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


def critique_said(plan: dict) -> dict | None:
    """What the critique came to, for the person."""
    rounds = plan.get("rounds") or []
    if plan["by_rules"]:
        return None
    if passed(plan):
        fixed = [p for r in rounds for p in r["problems"]]
        return {"level": "ok", "about": "critique", "says": f"Attacked {len(rounds)} times before it was drawn. "
                + (f"Fixed: {'; '.join(fixed[:3])}" if fixed else "Nothing was left to fix.")}
    if rounds and rounds[-1]["problems"]:
        return {"level": "look", "about": "critique", "says": "The critique is not happy with this one yet: "
                + "; ".join(rounds[-1]["problems"][:3])}
    return {"level": "look", "about": "critique", "says": "The idea had too little critique, because no model was free "
            "for it. Would a stranger understand it?"}


def follow_up_said(plan: dict) -> dict | None:
    f = plan.get("follow_up")
    return f and {"level": "look", "about": "follow-up", "says": f"This needs a follow-up post within {f['in_days']} "
                  f"day{'s' if f['in_days'] != 1 else ''}: \"{f['message']}\". Why: {f['why']}. Once this post is "
                  "approved "
                  "I'll remember it, draft it and plan its time."}


def brief_lines(plan: dict) -> list[str]:
    """The plan for the AI designer, which may still beat it."""
    if plan["by_rules"]:
        return [f"Type of post: {plan['kind']}. No idea yet: think of your own."]
    return [f"Type of post: {plan['kind']}. What it is really after: {plan['reading']}",
            f"The idea: {plan['chosen']} ({plan['why']})", f"Framework: {plan['framework']}"]
