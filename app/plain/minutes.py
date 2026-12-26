"""Meeting notes sorted by rules: what was decided, what has to be done and by whom, what is still open.

It quotes the notes and never rewrites their meaning. "We should post daily" is something to do or think about, not a
decision: a decision needs a word that says so, and a person still confirms each one.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

DEPARTMENT_WORDS = (
    ("outreach", r"csr|sponsors?\w*|funding|funders?|donors?|donations?|cold (?:e?mails?|calls?)|e?mails?|leads?|"
                 r"pitch(?:es|ing)?|outreach|follow[- ]?ups?|media|press|journalists?"),
    ("social", r"instagram|insta|linkedin|posts?|posting|reels?|captions?|grid|stories|content|hashtags?|followers|"
               r"social(?: media)?|carousels?|photos?|videos?|twitter|youtube|feed"),
    ("opportunities", r"grants?|competitions?|awards?|fellowships?|hackathons?|schemes?|science fairs?|"
                      r"appl(?:y|ying|ications?)|conferences?|opportunit(?:y|ies)|deadline"),
    ("partnerships", r"schools?|partners?|partnerships?|ngos?|colleges?|universit(?:y|ies)|principals?|institutes?|"
                     r"mou|collabs?|collaborat\w+|mentors?|volunteers?"),
    ("programme", r"sessions?|workshops?|curriculum|class(?:es)?|kits?|activit(?:y|ies)|lessons?|syllabus|batch|"
                  r"worksheets?|materials?|teach\w*|challenge"),
    ("strategy", r"strategy|goals?|brand(?:ing)?|vision|budget|website|hir(?:e|ing)|recruit\w*|priorit\w+|logo|"
                 r"name|registration|register"),
)
DECIDED = re.compile(r"\b(?:decided|agreed|finali[sz]ed|settled on|signed off|approved|(?:we'?re|we are|we will|we'll|"
                     r"will) go(?:ing)? with|final decision|it'?s final|is final|pakka|tay (?:hua|kiya|ho gaya)|"
                     r"final (?:hua|kiya|ho gaya))\b|^(?:decision|decided|agreed|final)\s*:", re.I)
UNDECIDED = re.compile(r"\b(?:not|never|n't|haven'?t|hasn'?t|didn'?t|yet to|still to|undecided|to be|nahi|if|once|"
                       r"until|before|after|when)\b[^.]{0,30}\b(?:decid\w+|agreed?|finali[sz]\w*|final|approved)\b|"
                       r"\bundecided\b|\bdecide (?:later|next|on this later)\b", re.I)
OPEN = re.compile(r"\?\s*$|^(?:who|what|when|where|which|how|should we|do we|can we|is there|are we)\b|"
                  r"\b(?:not sure|unclear|open question|tbd|to be decided|need to (?:decide|figure out)|undecided|"
                  r"still (?:open|pending)|pata nahi|dekhte hain)\b", re.I)
VERBS = (r"add|apply|arrange|ask|book|build|buy|call|change|check|clean|collect|compare|confirm|contact|create|"
         r"decide|design|draft|edit|email|finali[sz]e|find|finish|fix|follow up|get|give|go|invite|look|mail|make|meet|"
         r"message|order|organi[sz]e|pay|pitch|plan|post|prepare|print|publish|put|reach out|record|redo|register|"
         r"remind|reply|research|review|schedule|send|set up|share|shoot|sort|speak|start|submit|talk|test|try|"
         r"update|upload|visit|write")
TODO = re.compile(rf"^(?:to ?do|action(?: item)?|next step|task)\s*:|^(?:please |then |also |and )?(?:{VERBS})\b|"
                  r"\b(?:i'll|i will|we'll|we will|he'll|she'll|they'll|will|needs? to|have to|has to|must|should|"
                  r"let'?s|is going to|to follow up|follow up|(?:kar|bana|bhej|likh|dekh|bol|kha?ri?d)(?:na hai|ega|"
                  r"egi|enge|unga|ungi)|karna|karenge)\b|\b[a-z]{2,}na (?:hai|padega|hoga)\b", re.I)
NAMED_TO = re.compile(rf"^(?P<who>[A-Z][\w'-]+(?: and [A-Z][\w'-]+)?) (?:to|can|could) (?P<what>(?:{VERBS}|mentor|help|"
                      r"teach|lead|handle|own|take)\b.+)$")
SPEAKER = re.compile(r"^(?P<who>[A-Z][\w.'-]*(?: [A-Z][\w.'-]*){0,2})\s*(?:\([^)]*\))?:\s+(?P<said>.+)$")
STAMP = re.compile(r"^\s*(?:\[?\(?\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\)?\]?\s*(?:am|pm)?\s*[-–]?\s*)", re.I)
BULLET = re.compile(r"^\s*(?:[-*•‣▪–]+|\d{1,2}[.)]|\[[ xX]?\])\s*")
HEADING = re.compile(r"^(?:#+\s*)?(?P<name>decisions?(?: made| taken)?|decided|agreed|action(?: item| point)?s?|"
                     r"to[- ]?dos?|next steps?|tasks?|follow[- ]?ups?|open (?:questions?|points?|items?)|questions?|"
                     r"parking lot|attendees|present|participants|agenda|date|time|place|venue|notes|discussion|"
                     r"minutes|summary|meeting notes)\s*(?::\s*(?P<rest>.*))?$", re.I)
SMALL = {"hi", "hello", "hey", "ok", "okay", "yes", "yeah", "yep", "no", "nope", "haan", "ha", "thanks", "thank", "you",
         "bye", "good", "morning", "evening", "afternoon", "everyone", "all", "sure", "great", "cool", "nice", "right",
         "alright", "hmm", "um", "uh", "so", "well", "acha", "accha", "theek", "hai", "ji", "namaste", "perfect",
         "exactly", "can", "hear", "me", "see", "my", "screen", "sorry", "wait", "one", "second", "sec", "guys", "done",
         "got", "it", "true", "agreed", "sounds", "fine", "is", "that", "am", "i", "audible", "let's", "start", "begin"}
STOP = set(re.findall(r"[a-z]+", """
    the a an and or but if of to in on at for with is are was were be been it this that these those we i you he she they
    our your my their as so not do does did have has had will would can could should there here what which who when how
    about from by just more some very also then than into out up down"""))
MOST_NOTES, MOST_ITEMS = 8, 30


@dataclass
class Minutes:
    decisions: list[str] = field(default_factory=list)
    todo: list[str] = field(default_factory=list)
    open: list[str] = field(default_factory=list)
    said: list[str] = field(default_factory=list)      # everything else worth keeping, the weightiest first
    left_out: int = 0                                  # remarks not listed, and said so

    def summary(self) -> str:
        n = len(self.decisions) + len(self.todo) + len(self.open) + len(self.said) + self.left_out
        counts = ", ".join(f"{k} {w}" for k, w in ((len(self.decisions), "decided"), (len(self.todo), "to do"),
                                                   (len(self.open), "still open")) if k)
        out = [f"{n} point{'' if n == 1 else 's'}" + (f": {counts}." if counts else ", nothing decided or assigned.")]
        for name, items, most in (("Decided", self.decisions, 5), ("To do", self.todo, 6), ("Open", self.open, 4),
                                  ("Also said", self.said, 3)):
            if items:
                out.append(f"{name}:\n" + "\n".join(f"- {_short(x)}" for x in items[:most])
                           + (f"\n- and {len(items) - most} more" if len(items) > most else ""))
        if self.left_out:
            out.append(f"{self.left_out} smaller remark{'' if self.left_out == 1 else 's'} left out.")
        return "\n".join(out)


def _short(text: str, most: int = 160) -> str:
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0] + "..."


def department(text: str) -> str:
    """The department whose words are used most; the first of the list when two are level. "other" when none is."""
    best = max(((len(re.findall(rf"\b(?:{words})\b", text, re.I)), -i, name)
                for i, (name, words) in enumerate(DEPARTMENT_WORDS)))
    return best[2] if best[0] else "other"


def _points(notes: str) -> list[tuple[str, str, str]]:
    """(section, speaker, one thing said), with times, bullets, headings and pleasantries gone."""
    notes = notes.replace("’", "'")
    out, section, who = [], "", ""
    for raw in notes.splitlines():
        line = BULLET.sub("", STAMP.sub("", raw)).strip(" \t*")
        if not line:
            continue
        head = HEADING.match(line)
        if head and (head.group("rest") is not None or len(line.split()) <= 3):
            section, who, line = head.group("name").lower(), "", (head.group("rest") or "").strip()
            if not line:
                continue
        spoke = SPEAKER.match(line)
        if spoke:
            who, line = spoke.group("who"), spoke.group("said")
        if section.startswith(("attendee", "present", "participant", "date", "time", "place", "venue", "agenda")):
            if head or not spoke:
                continue
            section = ""
        pieces = re.split(r"(?<=[.!?])\s+|\s*;\s*|,? (?:and|aur) (?=[A-Z][\w'-]+ (?:will|to|should|can|needs)\b)|"
                          r",? (?:and|but) (?=(?:we|i) (?:will|should|need|have to|must|agreed|decided)\b)", line)
        for p in pieces:
            p = p.strip(" ,-")
            words = re.findall(r"[a-z']+", p.lower())
            if len(p) > 3 and not (len(words) <= 7 and all(w in SMALL for w in words)):
                out.append((section, who, p))
    return out


def _tidy(text: str) -> str:
    text = text.strip(" .")
    return text[:1].upper() + text[1:]


def _decision(text: str) -> str:
    text = re.sub(r"^(?:so |and |ok(?:ay)?,? |then )*", "", text, flags=re.I)
    m = re.match(r"^(?:(?:it was |it's |we(?: have|'ve)? |everyone |the team )?(?:all |finally )?(?:decided|agreed|"
                 r"decision|final(?: decision)?)(?: on| that)?\s*:?\s+)(?P<what>(?:to )?.{4,})$", text, re.I)
    return _tidy(re.sub(r"^to ", "", m.group("what"), flags=re.I) if m else text)


def _task(text: str, who: str) -> str:
    text = re.sub(r"^(?:to ?do|action(?: item)?|next step|task)\s*:\s*|^(?:so|and|ok(?:ay)?|then|yes|yeah|sure),?\s+",
                  "", text, flags=re.I)
    mine = re.match(r"^(?:i'll|i will|i(?: have|'ve got)? to|i need to|main)\s+(?P<what>.+)$", text, re.I)
    if mine and who:
        return f"{who}: {mine.group('what').strip(' .')}"
    named = NAMED_TO.match(text)
    if named:
        return f"{named.group('who')}: {named.group('what').strip(' .')}"
    return _tidy(re.sub(r"^(?:let'?s|we (?:should|need to|have to|must|will)|we'll) ", "", text, flags=re.I))


def read(notes: str) -> Minutes:
    out, said, seen = Minutes(), [], set()
    for section, who, p in _points(notes):
        if p.lower().strip(" .") in seen:
            continue
        seen.add(p.lower().strip(" ."))
        if section.startswith(("open", "question", "parking")) or (OPEN.search(p) and not DECIDED.search(p)) \
                or UNDECIDED.search(p):
            out.open.append(_tidy(p) + ("?" if p.endswith("?") and not p.strip(" .").endswith("?") else ""))
        elif section.startswith(("deci", "agreed")) or DECIDED.search(p):
            out.decisions.append(_decision(p))
        elif section.startswith(("action", "to", "next", "task", "follow")) or TODO.search(p) or NAMED_TO.match(p):
            out.todo.append(_task(p, who))
        else:
            said.append(_tidy(p))
    freq = Counter(w for p in said for w in _words(p))
    weigh = {p: sum(freq[w] for w in set(_words(p))) / (len(_words(p)) + 3) ** 0.5 + 2 * (department(p) != "other")
             for p in said}
    keep = said if len(said) <= MOST_NOTES else sorted(said, key=lambda p: -weigh[p])[:MOST_NOTES]
    out.said, out.left_out = keep, len(said) - len(keep)
    return out


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in STOP]
