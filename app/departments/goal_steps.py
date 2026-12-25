"""Which steps a goal needs (ADR-0025).

The words of the goal decide first: rules, so a goal starts sensibly with no AI connected. When the strategist's plan
comes back it may choose again, but only from the same short list. Everything on the list is a draft, research or a
request for approval. Nothing on it touches the founder's sessions or programmes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.pa.intents import audience_in

MOST = 5  # besides the plan and the count at the end
FUNDERS = ("csr", "foundation")


@dataclass(frozen=True)
class StepKind:
    name: str
    action: str  # the capability that does it
    title: str
    about: str  # what it is, for the strategist
    waits: bool = True  # builds on the plan; the others can start at once
    said: str = ""  # how a person names it


KINDS = {
    k.name: k
    for k in (
        StepKind("review", "critic.review", "Honest feedback first", "honest feedback on how we come across now", False,
                 r"feedback|reviews?|critiques?"),
        StepKind("week", "social.plan", "A week of posts", "a week of Instagram posts", True,
                 r"week of (?:instagram )?posts|weekly posts"),
        StepKind("post", "social.post", "The first post", "one social media post", True,
                 r"(?:first |social |social media )?post(?:s|ing)?"),
        StepKind("press", "pr.angles", "Press ideas and a note", "story ideas for journalists and a press note", True,
                 r"press(?: ideas| coverage| note)?|media coverage|journalists"),
        StepKind("partners", "partnerships.find", "Organisations worth contacting",
                 "research on organisations to contact", True, r"partners?|organisations|organizations|research"),
        StepKind("email", "outreach.campaign", "The email to them", "an email to the organisations found", True,
                 r"(?:cold )?e-?mail(?:s|ing)?|outreach"),
        StepKind("sponsors", "sponsorship.start", "Sponsors and funding",
                 "a standing request to email companies or foundations for funding", False,
                 r"sponsors?|sponsorship|funding|donors?"),
        StepKind("grants", "opportunities.find", "Grants and awards to apply for",
                 "research on grants, awards and competitions we can enter", False,
                 r"grants?|awards?|competitions?|opportunities"),
    )
}

# What a goal is about -> the steps that move it, the most useful first.
MONEY = re.compile(r"\b(?:fund(?:s|ing|ers?|rais\w*)|sponsor\w*|donat\w*|donors?|money|csr|lakhs?|crores?|rupees|"
                   r"rs)\b|₹", re.I)
AWARDS = re.compile(r"\b(?:grants?|awards?|schemes?|recognition)\b|\b(?:enter|win)\b.*\bcompetitions?\b", re.I)
VOLUNTEERS = re.compile(r"\b(?:volunteer\w*|recruit\w*|interns?|new members|team members)\b", re.I)
PARTNERS = re.compile(r"\bpartner\w*\b", re.I)
PEOPLE = re.compile(r"\b(?:schools?|colleges?|universit(?:y|ies)|institutes?|ngos?|principals?|teachers?)\b", re.I)
PRESS = re.compile(r"\b(?:press|newspapers?|journalists?|news|publicity|tv|radio|(?<!social )media)\b", re.I)
SOCIAL = re.compile(r"\b(?:instagram|insta|linkedin|twitter|followers?|following|social media|online|content)\b", re.I)
IMAGE = re.compile(r"\b(?:reputation|brand|image|profile|credib\w*)\b", re.I)
WIDE = re.compile(r"\b(?:visibility|awareness(?! (?:about|on)\b)|presence|audience|reach|known?|noticed|seen|famous)\b",
                  re.I)

NOT = r"\b(?:no|not|without|skip|don'?t(?: \w+)?|do not(?: \w+)?)\s+(?:any |the |more |a )?"


def _ruled_out_words() -> re.Pattern:
    return re.compile(rf"(?:[,;]\s*|\band\s+)?{NOT}(?:{'|'.join(k.said for k in KINDS.values())})\b", re.I)


def left_out(text: str) -> set[str]:
    """The steps the founder's own words rule out: "no press", "without emails"."""
    out = {k.name for k in KINDS.values() if re.search(rf"{NOT}(?:{k.said})\b", text, re.I)}
    if "email" in out:
        out.add("sponsors")  # that one is emails too
    if "post" in out:
        out.add("week")
    return out


def settle(names: list[str], *, not_these: set[str] = frozenset(), write_to: str = "") -> list[str]:
    """A list that makes sense together, in the order the work runs."""
    want = [n for n in dict.fromkeys(names) if n in KINDS and n not in not_these][:MOST]
    if "sponsors" in want and write_to in FUNDERS:  # the standing request already finds and writes to them
        want = [n for n in want if n not in ("partners", "email")]
    if "email" in want and "partners" not in want and "partners" not in not_these:
        want.append("partners")  # an email needs somebody to go to
    return [n for n in KINDS if n in want]


def choose(text: str, *, not_these: set[str] = frozenset()) -> tuple[list[str], str]:
    """(steps, what the goal is about in a few words), from the goal's own words."""
    banned = left_out(text) | set(not_these)
    said = _ruled_out_words().sub(" ", text)
    names: list[str] = []
    about: list[str] = []

    def add(what: str, *steps: str) -> None:
        about.append(what)
        names.extend(steps)

    social = "post" if "week" in banned or re.search(r"\b(?:linkedin|twitter)\b", said, re.I) else "week"
    money = bool(MONEY.search(said))
    if money:
        add("money", "sponsors", "grants", "post")
    if AWARDS.search(said):
        add("grants and recognition", "grants", *(() if money else ("press",)))
    if VOLUNTEERS.search(said):
        add("finding people to help", "post", "partners", "email")
    elif PARTNERS.search(said) or (PEOPLE.search(said) and not money):
        add("reaching organisations", "partners", "email", "post")
    if PRESS.search(said):
        add("the press", "press", "post")
    if SOCIAL.search(said):
        add("social media", social, "review")
    elif IMAGE.search(said):
        add("how we come across", "review", "post", "press")
    if not about and WIDE.search(said):
        add("being better known", "post", "press", "partners", "email")
    if not about:
        add("spreading one message", "post", "press")
    if "week" in names and "week" not in banned:
        names = [n for n in names if n != "post"]
    write_to = "csr" if money and not PARTNERS.search(said) and not VOLUNTEERS.search(said) else ""
    steps = settle(names, not_these=banned, write_to=write_to)
    # Everything useful was ruled out: the least that still moves a goal.
    return steps or settle(["post", "grants", "review"], not_these=banned)[:1], " and ".join(about)


def params_for(name: str, title: str, brief: str = "") -> dict[str, str]:
    """What a step needs to know when there is no plan, or the plan doesn't say."""
    text = f"{title} {brief}"
    if name == "post":
        channel = "linkedin" if re.search(r"\blinkedin\b", text, re.I) else "x" if re.search(
            r"\btwitter\b", text, re.I) else "instagram"
        return {"channel": channel}
    if name in ("partners", "email"):
        return {"audience": audience_in(text, "institute" if VOLUNTEERS.search(text) else "school"), "goal": title}
    if name == "sponsors":
        return {"audience": "foundation" if re.search(r"\bfoundations?\b", text, re.I) else "csr", "goal": title}
    if name == "grants":
        return {"focus": title}
    return {"about": title} if name in ("press", "review") else {}


def subject(title: str, org: str) -> str:
    """What a post for this goal is about when there is no plan: the goal's topic, never the goal itself."""
    t = _ruled_out_words().sub(" ", title).strip(" ,;")
    if VOLUNTEERS.search(t):
        return f"volunteering with {org}"
    t = re.sub(r"\s+(?:over|in|for|during|by|within|before)\s+(?:the\s+)?(?:next|this|coming|january|february|march|"
               r"april|may|june|july|august|september|october|november|december)\b.*$", "", t, flags=re.I)
    t = re.sub(r"\s+(?:on|for)\s+(?:our\s+)?(?:instagram|insta|linkedin|twitter|social media)\b.*$", "", t, flags=re.I)
    m = re.search(r"\b(?:about|on|for)\s+(.{3,})$", t, re.I)
    if m and not re.search(r"\b(?:our work|us|grants?|awards?)\b", m.group(1), re.I):
        return m.group(1).strip()
    return f"what {org} does"


def menu(not_these: set[str]) -> str:
    """The strategist's list, added to its instructions when the plan belongs to a goal."""
    lines = "\n".join(f"- {k.name}: {k.about}" for k in KINDS.values() if k.name not in not_these)
    return f"""

Also choose the steps this goal needs, only from this list, 1 to {MOST} of them. Take the ones that really move this
goal and leave the rest out: most goals don't need them all.
{lines}
Add them at the end of your reply. Where no chosen step uses FIRST POST, PRESS ANGLE, WRITE TO or ASK, write "none".
STEPS:
- <step>: <why this goal needs it, a few words>"""


def parse_steps(text: str) -> dict[str, str]:
    """{step: why}, from the strategist's list. Anything not on our list is ignored."""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        m = re.match(r"^\s*(?:[-*•]|\d+[.)])?\s*\**\s*([a-z]+)\s*\**\s*(?:[:\-–]+\s*\**\s*(.*))?$", line, re.I)
        if m and m.group(1).lower() in KINDS:
            out.setdefault(m.group(1).lower(), " ".join((m.group(2) or "").split())[:160])
    return out


def named(text: str) -> str:
    """The step a person means: "grants", "a week of posts"."""
    said = re.sub(r"^(?:an?|the|some|more|step)\s+", "", text.strip().lower())
    return next((k.name for k in KINDS.values() if said == k.name or re.fullmatch(k.said, said)), "")
