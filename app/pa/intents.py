"""What a plain sentence asks a department to do (ADR-0019).

Rules first: they need no AI, cost nothing and always give the same answer. A free model is asked only when a sentence
is clearly an instruction and no rule knows it, and its answer is used only if it names something a department can do.

Thinking aloud stays thinking aloud: "maybe we should find sponsors" starts nothing. Nor does anything that would plan
the founder's own programmes, or a sentence that says not to.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app.core.facts import Sensitivity
from app.pa.speech_acts import BRAINSTORM, PROPOSAL, Act, classify
from app.router.policy import CallResult, Priority, Router


@dataclass
class Intent:
    action: str  # a capability ("social.post"), "goal", or a question ("ask.waiting")
    title: str
    params: dict[str, str] = field(default_factory=dict)


POLITE = re.compile(
    r"^\s*(?:(?:hey|hi|ok|okay|so|and|also)[\s,]+)?(?:(?:please|kindly|pls)[\s,]+)?"
    r"(?:(?:can|could|would|will) you\s+(?:please\s+)?|i(?:'d| would) like you to\s+|"
    r"i (?:need|want) you to\s+|go and\s+|help (?:me|us)\s+(?:to\s+)?)?(?:please\s+)?",
    re.I,
)
NOT_NOW = re.compile(r"\b(don'?t|do not|never|stop|no need|not yet|mat karo|avoid|without)\b", re.I)
COMMAND = re.compile(r"^[a-z][a-z ]{1,24}:", re.I)  # "lead: ...", "notes: ...": the typed commands

CHANNELS = {
    "instagram": "instagram",
    "insta": "instagram",
    "ig": "instagram",
    "linkedin": "linkedin",
    "x": "x",
    "twitter": "x",
}
# The kinds of organisation outreach writes to, in the words people use for them.
AUDIENCES = (
    ("csr", r"csr|compan(?:y|ies)|corporates?|sponsors?"),
    ("foundation", r"foundations?|trusts?|funders?|donors?"),
    ("media", r"media|journalists?|press|newspapers?|reporters?|editors?"),
    ("school", r"schools?|principals?"),
    ("institute", r"institutes?|colleges?|universit(?:y|ies)|makerspaces?"),
    ("ngo", r"ngos?|non-?profits?"),
    ("brand", r"brands?"),
)
FIND = (r"(?:find|get|bring|look for|search(?: for)?|need|want|identify|approach|reach out to|contact|attract|"
        r"target|shortlist)")


def audience_in(text: str, default: str = "") -> str:
    return next((kind for kind, words in AUDIENCES if re.search(rf"\b(?:{words})\b", text, re.I)), default)


def _topic(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" .!?,;:\"'")


def _post(m: re.Match, text: str) -> Intent:
    topic, channel = _topic(m.group("topic")), (m.groupdict().get("channel") or "").lower()
    tail = re.search(r"\s+(?:for|on|to)\s+(?:our\s+)?(instagram|insta|ig|linkedin|twitter|x)(?:\s+page)?$", topic, re.I)
    if tail:
        channel, topic = channel or tail.group(1).lower(), topic[: tail.start()]
    channel = CHANNELS.get(channel, "instagram")
    return Intent(
        "social.post",
        f"{channel.capitalize() if channel != 'x' else 'X'} post: {topic}",
        {"topic": topic, "channel": channel},
    )


def _from_photos(m: re.Match, text: str) -> Intent:
    kind = "reel" if m.group("kind").lower().startswith("reel") else "dump"
    topic = _topic(m.group("topic") or "") or "the last session"
    return Intent("social.photos", f"{'Reel' if kind == 'reel' else 'Photo dump'}: {topic}",
                  {"kind": kind, "topic": topic})


def _email(m: re.Match, text: str) -> Intent | None:
    to, why, said = _topic(m.group("to")), _topic(m.group("why") or ""), m.groupdict()
    group = re.fullmatch(
        r"(?:the |our |some |all |local |delhi |a few )*(?:csr|education|stem)?\s*(?:teams?|heads?|"
        r"compan(?:y|ies)|corporates|foundations|trusts|funders|donors|schools|colleges|institutes|"
        r"universities|ngos|brands|journalists|reporters|media|press|sponsors|principals)"
        r"(?: (?:in|near|around|of) .+)?",
        to,
        re.I,
    )
    if group:
        kind = audience_in(to, "csr")
        goal = why or f"start conversations with {to}"
        return Intent("outreach.campaign", f"Email to {to}: {goal}", {"audience": kind, "goal": goal, "who": to})
    if not why:
        why = _topic(said.get("kind") or "") or "a short, friendly message"
    kind = _topic(said.get("kind") or "")
    purpose = f"{kind}: {why}" if kind and kind.lower() not in why.lower() else why
    return Intent("outreach.email", f"Email to {to}: {purpose}", {"to": to, "purpose": purpose})


def _start(department: str, audience: str) -> Callable:
    def make(m: re.Match, text: str) -> Intent:
        kind = audience_in(text, audience)
        if department == "partnerships" and kind in ("csr", "foundation", "media"):
            kind = audience
        return Intent(f"{department}.start", _topic(text), {"goal": _topic(text), "audience": kind})

    return make


def _say(action: str, **params: str) -> Callable:
    """A fixed action; values like "{topic}" are filled from the pattern's named groups, "{text}" is the sentence."""

    def make(m: re.Match, text: str) -> Intent:
        groups = {k: _topic(v or "") for k, v in m.groupdict().items()} | {"text": _topic(text)}
        return Intent(action, _topic(text), {k: v.format(**groups) for k, v in params.items()})

    return make


MAKE = r"(?:make|create|write|draft|do|prepare|design|generate|put together|get|give me|i need|we need|i want|i'd like)"
RULES: list[tuple[re.Pattern, Callable[[re.Match, str], Intent | None]]] = [
    (re.compile(p, re.I), make)
    for p, make in [
        # -- questions the records answer, no AI needed ------------------------------------------------
        (
            r"^(?:show(?: me)?|what(?:'s| is| are)?|list|anything)\b.{0,20}\b(?:waiting|pending)\b.{0,30}$",
            _say("ask.waiting"),
        ),
        (
            r"^what(?:'s| is| are)?\s+(?:we|you|everyone|the team|anantam)\s+(?:working on|doing|up to).*$",
            _say("ask.work"),
        ),
        (
            r"^(?:what(?:'s| is| are)?|how(?:'s| is| are)?)\s+(?:is |are )?(?:each|every|the|all(?: "
            r"the)?)?\s*departments?\b.*$",
            _say("ask.departments"),
        ),
        (r"^what (?:did|have) (?:we|i) decided?\b(?P<about>.*)$", _say("ask.decisions", about="{about}")),
        (
            r"^(?:what(?:'s| is)|show(?: me)?|tell me)\s+(?:our|the)\s+(?:current\s+)?(?:strategy|plan)$",
            _say("ask.strategy"),
        ),
        (
            r"^(?:check|show(?: me)?|open|read|what(?:'s| is) in)\s+(?:the |our |my )?(?:mailbox|inbox|e?mails?|"
            r"replies)$",
            _say("ask.mailbox"),
        ),
        (r"^(?:what(?:'s| is| are)|show(?: me)?|find|any)\b.*\btrend(?:s|ing)\b.*$", _say("ask.trends")),
        (r"^follow[\s-]?up\b.*\b(?:leads?|repl(?:y|ied)|answer(?:ed)?|emails?)\b.*$", _say("ask.followups")),
        (
            r"^(?:summari[sz]e|recap|what happened in|what came out of)\s+(?:our |the |my )?(?:last |latest "
            r")?meeting.*$",
            _say("ask.meeting"),
        ),
        (
            r"^(?:what do (?:you|we) (?:know|remember) about|what have you got on|tell me about)\s+(?P<about>.{2,})$",
            _say("ask.about", about="{about}"),
        ),
        # -- one post, never a campaign ----------------------------------------------------------------
        (
            rf"^(?:{MAKE}\s+)?(?:me\s+|us\s+)?(?:an?\s+|one\s+|the\s+)?(?:new\s+|quick\s+|short\s+)?"
            r"(?P<channel>instagram|insta|ig|linkedin|twitter|x|social(?: media)?)?\s*post\s+(?:something\s+)?"
            r"(?:about|on|for|announcing|celebrating|saying|thanking)\s+(?P<topic>.{3,})$",
            _post,
        ),
        (
            rf"^{MAKE}\s+(?:me\s+|us\s+)?(?:an?\s+|one\s+|the\s+)?(?:new\s+|quick\s+|short\s+)?"
            r"(?P<channel>instagram|insta|ig|linkedin|twitter|x)?\s*captions?\s+(?:for|about|on)\s+"
            r"(?!(?:this|that|the|my|our) (?:\w+ )?(?:posts?|drafts?|reels?|cards?|one)\b)(?P<topic>.{3,})$",
            _post,
        ),
        (
            rf"^{MAKE}\s+(?:me\s+|us\s+)?(?:an?\s+|one\s+|the\s+)?(?:new\s+|quick\s+|short\s+)?"
            r"(?:instagram\s+|insta\s+|ig\s+)?(?P<kind>reels?|(?:photo\s+)?(?:dump|carousel))"
            r"(?:\s+(?:from|about|of|for|on|with|using)\s+(?P<topic>.{3,}))?$",
            _from_photos,
        ),
        # -- content -----------------------------------------------------------------------------------
        (
            r"^(?:plan|make|create|draft|write|prepare)\s+(?:the |our |a |an )?(?:next week'?s?|this week'?s?|"
            r"weekly|upcoming)?\s*"
            r"(?:instagram |social(?: media)? |content )?(?:posts|content (?:plan|calendar)|posting (?:plan|"
            r"schedule)|calendar|"
            r"content)(?: for (?:the )?(?:next |coming |this )?week)?$",
            _say("social.plan"),
        ),
        # -- email -------------------------------------------------------------------------------------
        (
            r"^(?:write|draft|send|prepare|compose|make)\s+(?:me\s+)?(?:an?\s+|the\s+)?(?P<kind>[\w' -]{0,40}?)\s*"
            r"(?:e-?mail|mail|letter|message|(?<=thank you )note|(?<=thank-you )note|(?<=follow-up "
            r")note)\s+to\s+(?P<to>.+?)(?:\s+(?:about|asking(?: them)?(?: for| to)?|regarding|"
            r"thanking(?: them)?(?: for)?|to (?:ask|say|thank|invite|request)(?: them)?(?: for| to)?|for|saying|"
            r"inviting(?: them)?"
            r"(?: to)?)\s+(?P<why>.+))?$",
            _email,
        ),
        (
            r"^(?:e-?mail|mail|write to|reply to)\s+(?P<to>.+?)\s+(?:about|asking(?: them)?(?: for| to)?|regarding|"
            r"thanking(?: them)?(?: for)?|to (?:ask|say|thank|invite|request)(?: them)?(?: for| to)?|saying(?: that)?|"
            r"inviting(?: them)?(?: to)?)\s+(?P<why>.+)$",
            _email,
        ),
        (
            r"^(?:write|draft|send|prepare)\s+(?:me\s+)?(?:an?\s+|the\s+)?reply\s+to\s+(?P<to>.+?)"
            r"(?:\s+(?:about|saying(?: that)?|asking(?: for| to)?|thanking(?: them)?(?: for)?)\s+(?P<why>.+))?$",
            lambda m, t: _email(m, t) if m.group("why") else Intent(
                "outreach.email", f"Reply to {_topic(m.group('to'))}",
                {"to": _topic(m.group("to")), "purpose": "a reply to their last message"}),
        ),
        # -- press and stories -------------------------------------------------------------------------
        (
            r"^(?:write|draft|create|make|prepare)\s+(?:me\s+)?(?:an?\s+|the\s+)?(?:blog(?: post| story)?|"
            r"article|story|"
            r"press (?:release|note))\s+(?:about|on|for|announcing)\s+(?P<about>.{3,})$",
            _say("pr.story", about="{about}"),
        ),
        (
            rf"^(?:{FIND}|improve|increase)\b.*\b(?:press|media|news|newspaper)\s*(?:coverage|attention|features?|"
            r"mentions?)?"
            r"\b(?!.*\b(?:e?mail|social)\b).*$|^(?:get|generate|plan)\b.*\bpublicity\b.*$",
            _say("pr.angles", topic="{text}"),
        ),
        # -- money, opportunities, partners ------------------------------------------------------------
        (
            r"^(?!research .*\bschemes?)(?:find|look for|search(?: for)?|get|any|are there(?: any)?|what|which|"
            r"show(?: me)?|"
            r"scout(?: for)?|research)\b.*\b"
            r"(?:grants?|competitions?|awards?|fellowships?|schemes?|conferences?|opportunit(?:y|ies)|"
            r"hackathons?)\b.*$",
            _say("opportunities.find", focus="{text}"),
        ),
        (
            rf"^{FIND}\b.*\b(?:sponsors?|sponsorships?|funding|funders?|donors?|donations?|csr)\b.*$|^raise "
            rf"(?:money|funds)\b.*$",
            _start("sponsorship", "csr"),
        ),
        (
            r"^(?:who|which \w+) (?:should|could|can) we (?:partner|work|collaborate) with.*$",
            _say("partnerships.find", audience="school", focus="{text}"),
        ),
        (
            rf"^{FIND}\b.*\b(?:partners?|partnerships?|collaborat\w+|schools?|ngos?|colleges?|institutes?|"
            r"universities|brands?)"
            r"\b.*$",
            _start("partnerships", "school"),
        ),
        # -- numbers and honest feedback ---------------------------------------------------------------
        (
            r"^(?:analy[sz]e|measure|report on|review|give (?:me|us) (?:a |the )?(?:report|"
            r"numbers))\b.*\b(?:instagram|social|posts?|"
            r"page|outreach|reach|engagement|performance|numbers|results|emails?|growth)\b.*$|"
            r"^how (?:is|are|did|do|has|have)\b.*\b(?:instagram|posts?|page|outreach|emails?|campaigns?|numbers)\b.*$",
            _say("analyst.report"),
        ),
        (
            r"^(?:give (?:me|us)\s+)?(?:some\s+|your\s+)?(?:honest\s+|candid\s+|critical\s+)?feedback "
            r"on\s+(?P<about>.{3,})$|"
            r"^(?:critique|critici[sz]e|poke holes in|be honest about|stress[- ]?test)\s+(?P<it>.{3,})$",
            lambda m, t: Intent("critic.review", _topic(t), {"about": _topic(m.group("about") or m.group("it"))}),
        ),
        # -- the developer -----------------------------------------------------------------------------
        (
            r"^(?:build|create|set up|setup|start|make|add)\s+(?:me\s+)?(?:an?\s+|our\s+|"
            r"the\s+)?(?P<name>[\w' -]{2,50}?)\s+"
            r"(?:pipeline|integration|automation|channel)(?:\s+(?:to|for|that)\s+(?P<goal>.+))?$",
            lambda m, t: Intent(
                "developer.pipeline", _topic(t), {"name": _topic(m.group("name")), "goal": _topic(m.group("goal") or t)}
            ),
        ),
        # -- strategy, and goals that need several departments -----------------------------------------
        (
            r"^(?:run|create|start|launch|plan|make|prepare|draft)\s+(?:an?\s+|our\s+|"
            r"the\s+)?(?:[\w-]+\s+){0,3}campaign\s+"
            r"(?:for|about|on|around|to)\s+(?P<topic>.{3,})$",
            _say("goal", goal="{text}"),
        ),
        (
            r"^(?:increase|grow|improve|boost|raise|expand|build|strengthen|widen)\b.*\b(?:visibility|awareness|"
            r"presence|reach|"
            r"following|followers|audience|recognition|reputation|publicity|brand|profile)\b.*$|"
            r"^(?:get|make)\s+(?:us|anantam|our work|people)\b.*\b(?:noticed|known|seen|famous|know about)\b.*$",
            _say("goal", goal="{text}"),
        ),
        (
            r"^(?:draft|write|create|make|prepare|build|plan|think through|work out)\s+(?:an?\s+|our\s+|"
            r"the\s+)?.{0,40}\b"
            r"(?:strategy|growth plan|action plan|outreach plan|marketing plan)\b.*$",
            _say("strategist.plan", goal="{text}"),
        ),
    ]
]


# Hinglish, for the requests made most. The verb comes last: "hackathon ke baare mein ek post banao".
_DO = (r"(?:bana(?:o|na|do|dijiye|iye)?|likh(?:o|na|do)?|taiyaa?r kar(?:o|do)?|dh(?:oo?|u)ndh?(?:o|na|do)?|"
       r"khoj(?:o|na|do)?|chahiye)")
_DO = rf"{_DO}(?:\s+(?:do|de|dena|dijiye|hai|hain|na))?"
HINDI_RULES: list[tuple[re.Pattern, Callable[[re.Match, str], Intent | None]]] = [
    (re.compile(p, re.I), make)
    for p, make in [
        (rf"^(?P<topic>.+?)\s+(?:ke (?:baa?re|bare) (?:mein|me|mai)|par|pe|ka|ki|ke liye)\s+(?:ek\s+)?"
         rf"(?P<channel>instagram|insta|ig|linkedin|twitter|x)?\s*(?:pe |par )?post\s+{_DO}$", _post),
        (rf"^(?:naye?\s+|kuch\s+|koi\s+)?(?:sponsors?|sponsorship|funding|donors?|csr companies)\s+{_DO}$",
         _start("sponsorship", "csr")),
        (rf"^(?:naye?\s+|kuch\s+|koi\s+)?(?:grants?|competitions?|awards?|schemes?|hackathons?|opportunit(?:y|ies))\s+"
         rf"{_DO}$", _say("opportunities.find", focus="{text}")),
        (rf"^(?:naye?\s+|kuch\s+|koi\s+)?(?:schools?|partners?|ngos?|colleges?)\s+{_DO}$",
         _start("partnerships", "school")),
        (rf"^(?:weekly\s+|numbers ki\s+|instagram ki\s+)?report\s+{_DO}$", _say("analyst.report")),
        (rf"^(?:agle hafte (?:ke|ka|ki)\s+)?(?:posts?|content)(?: ka)?\s+plan\s+{_DO}$", _say("social.plan")),
    ]
]


def recognise(text: str) -> Intent | None:
    """What the sentence asks for, by rule, or None. Never for thinking aloud, reports, decisions or "don't"."""
    raw = _topic(text)
    if len(raw) < 6 or len(raw) > 400 or COMMAND.match(raw):
        return None
    c = classify(text)
    if c.crosses_boundary or c.act in (Act.REPORT, Act.DECISION, Act.COMMITMENT):
        return None
    low, said = raw.lower(), POLITE.sub("", raw, count=1).strip()
    if NOT_NOW.search(low) or any(re.search(p, low) for p in BRAINSTORM):
        return None
    if not text.strip().endswith("?") and any(re.search(p, low) for p in PROPOSAL):
        return None  # "we should find sponsors" is a proposal; a question isn't
    for pattern, make in RULES + HINDI_RULES:
        m = pattern.match(said)
        if m:
            found = make(m, said)
            if found is not None:
                return found
    return None


ROUTE = """You route one instruction from the founder of {org} to a department. Choose the ONE action that does what is
asked, or "none" if no action really fits or the message only shares a thought.
ACTIONS:
{actions}
Reply with JSON only: {{"action": "<key or none>", "params": {{"<name>": "<value taken from the message>"}}}}"""


def ask_model(router: Router | None, text: str, capabilities: dict, org_name: str) -> Intent | None:
    """A free model's routing of an instruction no rule knows. Only a known action with its parameters is accepted."""
    if router is None:
        return None
    actions = "\n".join(
        f"- {c.key}: {c.label}" + (f" ({'; '.join(f'{k}: {v}' for k, v in c.params.items())})" if c.params else "")
        for c in capabilities.values()
        if not c.key.startswith("analyst.") or c.key == "analyst.report"
    )
    res = router.call(
        "classify",
        Sensitivity.INTERNAL,
        {
            "messages": [
                {"role": "system", "content": ROUTE.format(org=org_name, actions=actions)},
                {"role": "user", "content": text[:800]},
            ],
            "max_tokens": 150,
        },
        priority=Priority.INTERACTIVE,
    )
    if not isinstance(res, CallResult) or not isinstance(res.output, str):
        return None
    m = re.search(r"\{.*\}", res.output, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        return None
    cap = capabilities.get(str(data.get("action", ""))) if isinstance(data, dict) else None
    given = data.get("params") if cap is not None else None
    if cap is None or not isinstance(given, dict):
        return None
    params = {k: _topic(str(v))[:300] for k, v in given.items() if k in cap.params and str(v or "").strip()}
    if any(k not in params for k in cap.params if not cap.params[k].startswith("optional")):
        return None
    return Intent(cap.key, _topic(text), params)
