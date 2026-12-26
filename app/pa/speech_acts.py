"""Speech-act classification for the founder's messages (Blueprint V2.2, section 8).

A fast rule layer runs first (English, Hindi and Hinglish). A model may refine later, but the
rules below already enforce the two safety properties:
  1. ambiguity resolves downward (a plain statement before an idea, an idea before a proposal, a proposal before a
     decision); anything the rules can't place is a STATEMENT and gets a conversational reply (ADR-0029);
  2. requests that would make the AOS plan or schedule the founder's programmes are flagged.

Rules that start a workflow (a session report, a decision read-back) need clear wording. When they are only fairly
sure, the classification says `unsure` and the dispatcher asks before starting anything.
"""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass


class Act(str, enum.Enum):
    BRAINSTORM = "brainstorm"
    QUESTION = "question"
    EXPLORATION = "exploration_request"
    INSTRUCTION = "instruction"
    PROPOSAL = "proposal"
    DECISION = "decision"
    COMMITMENT = "commitment"
    REPORT = "submission"          # "here's what happened" -> intake, not a speech act
    DISCUSSION = "discussion"      # asks for an opinion, advice, a comparison, or thinks aloud: Arthur engages
    STATEMENT = "statement"        # anything else: a conversational reply, nothing filed or decided


@dataclass
class Classification:
    act: Act
    crosses_boundary: bool = False
    needs_readback: bool = False
    reason: str = ""
    unsure: bool = False           # a workflow rule matched only weakly: confirm before starting it


def _has(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text) for p in patterns)


ACTIVITY = r"\b(session|workshop|class|event|visit|demo|programme|program|training|camp|bootcamp)\b"
KIDS = r"\b\d{1,4}\s*(kids|students|children|bachche|bacche|participants)\b"

# A decision needs an explicit marker, and is never a question or thinking aloud.
DECISION = [r"^(decided|decision|final|finali[sz]ed|confirmed)\s*[:,\-]",
            r"\b(i|we)\s*(have |'ve )?(decided|finali[sz]ed|settled on)\b", r"\bthe decision is\b",
            r"\b(it'?s|that'?s|this is) (final|decided|settled)\b", r"\b(we'?re|we are) going with\b",
            r"\b(go|going) ahead with\b", r"^(please )?approve\b", r"\bwe('ve| have)? approved\b",
            r"\bpakka\b", r"\bfix (kar|kr) do\b", r"\btay (ho gaya|kar liya)\b"]
COMMITMENT = [r"\btell .+ (we'?ll|we will|that we)\b", r"\bconfirm (to|with) \w+", r"\bpromise\b",
              r"\bcommit\b", r"\bbata do .+ (aayenge|karenge)\b"]
PROPOSAL = [r"\blet'?s\b", r"\bwe should\b(?!n'?t|'ve| have)", r"\bshall we\b", r"\bkarte hain\b", r"\bkarenge\b"]
# Speculative words: they keep a sentence from being read as a decision or an instruction (also used by intents).
BRAINSTORM = [r"\bthinking\b", r"\bmaybe\b", r"\bwhat if\b", r"\bidea\b", r"\bsoch (raha|rahi|rhe)\b",
              r"\bshayad\b", r"\bcould we\b", r"\bkya pata\b"]
# The person clearly offers an idea: it is noted for the strategist, and Arthur still replies in conversation.
IDEA = [r"^(an? )?idea\b", r"\b(i have|i'?ve got|got|here'?s) an idea\b", r"\bwhat if we\b",
        r"\bwe (should|could|might)\b(?!n'?t|'ve| have)", r"\bcould we\b", r"\bwhy don'?t we\b",
        r"\bhow about (we|doing|starting|making|running|trying|an?)\b", r"\bmaybe we (can|could|should)\b",
        r"^suggestion\s*:", r"\bi suggest (we|that)\b", r"\bkyun na\b", r"\bidea (hai|h)\b"]
# Asked as a question, only these offer an idea ("are there grants we could try?" doesn't).
IDEA_ASKED = [r"^(an? )?idea\b", r"\bwhat if we\b", r"\bcould we\b", r"\bwhy don'?t we\b",
              r"\bhow about (we|doing|starting|making|running|trying|an?)\b", r"\bmaybe we (can|could|should)\b",
              r"\bkyun na\b"]
# Asks for Arthur's view, or thinks aloud: discussion and recommendation mode.
DISCUSS = [r"\bwhat do you (think|reckon|suggest|recommend|advise)\b", r"\bdo you think\b",
           r"\b(your|ur) (opinion|view|views|take|thoughts|advice|recommendation)\b",
           r"\bwhat (would|should) (you|i|we) (do|say|pick|choose|go with)\b", r"^should (i|we)\b",
           r"\bshould (i|we)\b.*\?$", r"\bpros and cons\b", r"\bpros\b.*\bcons\b", r"\btrade-?offs?\b",
           r"\b(any|some|your|need|want|give me)( \w+)? (advice|suggestions?|recommendations?)\b",
           r"\b(which|what) (is|'s|would be|will be) better\b", r"\bwhich (one|option)\b.*\?$",
           r"\b\w+ (vs\.?|versus) \w+", r"\bhelp me (decide|think|choose|figure|weigh|work out)\b",
           r"\bthink (it|this|that) through\b", r"\b(let'?s|can we|could we) (talk|discuss|think|chat)\b",
           r"\bi'?m (thinking (about|of|whether|if)|wondering|torn|not sure|unsure|confused|undecided|stuck|"
           r"worried|nervous|anxious|concerned)\b", r"\bi (can'?t|cannot) decide\b",
           r"\bi don'?t know (if|whether|which|what to)\b", r"\bis it (worth|a good idea|wise|smart)\b",
           r"\b(would|does) it make sense\b", r"\bwould it be (better|wise|smart)\b",
           r"\bkya (karna chahiye|karu|karun|karein|karen|lagta hai)\b", r"\b(tumhe|aapko) kya lagta\b",
           r"\b(sahi|better|theek) rahega\b", r"\bsamajh nahi aa raha\b", r"\bconfused (hoon|hu|hun)\b"]
EXPLORE = [r"\blook into\b", r"\bresearch\b", r"\bfind out\b", r"\bexplore\b", r"\bcheck (if|whether)\b",
           r"\bpata (karo|kar)\b", r"\bdekho (ki|kya)\b"]
INSTRUCT = [r"^(please )?(draft|write|send|make|create|prepare|post|schedule the post|remind|add|"
            r"remove|pause|give)\b", r"\b(bana do|bhej do|likh do|kar do|daal do)\b"]
# A finished session, said plainly: the report intake starts (it still asks before anything is confirmed).
DONE = (r"\b(done|over|finished|completed|wrapped up|went (well|great|fine|ok|okay|smoothly)|khatam|ho gaya|"
        r"hogaya|ho gya|happened)\b")
PAST_DID = (r"(\b(we|i|they)\s+(just\s+)?(did|held|ran|conducted|hosted|completed|finished)|"
            r"^(just\s+)?(conducted|held|ran|hosted|completed|finished))\s+"
            r"((the|a|an|our|my|today'?s|aaj ka|another)\s+)?([\w-]+\s+){0,3}?")
FUTURE = re.compile(r"\b(will|tomorrow|next|upcoming|going to|gonna|planned|scheduled|hoga|hogi|karenge)\b")
REPORT = [ACTIVITY + r"[^?]*" + DONE,
          PAST_DID + ACTIVITY,
          KIDS + r"[^?]*\b(came|attended|joined|showed up|turned up|aaye|aaye the|were there)\b",
          r"\b(done|finished|completed|ho gaya|hogaya)\b[^?]*" + KIDS,
          KIDS + r"[^?]*" + DONE,
          r"\bsession report\b"]
# Sounds like a report, but not clearly: ask before starting the intake.
MAYBE_REPORT = [ACTIVITY + r"[^?]*\b(was|were|went)\b", r"\b(we|i) had (a|an|our|the) ([\w-]+ ){0,2}?" + ACTIVITY,
                r"\b(done today|aaj ho gaya|we did it|held it|conducted it|it happened)\b",
                r"\b(kids|students|children|bachche|bacche)\b[^?]*\b(loved|enjoyed|came|attended)\b"]
QUESTION_START = r"^(what|how|when|where|who|why|which|did|do|does|is|are|can|kya|kab|kaise|kitne|kaun)\b"

# The AOS never plans, schedules or assigns the founder's real-world work.
BOUNDARY = [r"\bplan (the|my|our) (workshop|session|event|programme|program)\b",
            r"\bschedule (my|our|the) (sessions?|workshops?|events?|week)\b",
            r"\b(design|create) (the )?(session|lesson) plan\b",
            r"\bwhen should i (run|do|conduct)\b", r"\bassign me\b",
            r"\b(book|arrange) (the )?(venue|room|bus|transport)\b"]


def _question(t: str) -> bool:
    return t.endswith("?") or bool(re.search(QUESTION_START, t))


def classify(message: str, *, has_media: bool = False) -> Classification:
    t = message.strip().lower().replace("\u2019", "'")
    crosses = _has(t, BOUNDARY)
    question = _question(t)
    later = bool(FUTURE.search(t))                         # "will be done by 5" is no report

    if has_media or (not question and not later and _has(t, REPORT)):
        return Classification(Act.REPORT, crosses, False, "report or media")
    if not question and not later and _has(t, MAYBE_REPORT) and not _has(t, IDEA + DISCUSS):
        return Classification(Act.REPORT, crosses, False, "sounds like a report", unsure=True)
    if _has(t, COMMITMENT):
        return Classification(Act.COMMITMENT, crosses, True, "external commitment")
    # A decision needs an explicit marker; "let's" alone is only a proposal, and a question is never a decision.
    if _has(t, DECISION) and not question and not _has(t, BRAINSTORM + DISCUSS):
        return Classification(Act.DECISION, crosses, True, "explicit decision marker")
    if _has(t, EXPLORE):
        return Classification(Act.EXPLORATION, crosses, False, "asks for research")
    if _has(t, DISCUSS):
        return Classification(Act.DISCUSSION, crosses, False, "asks for a view, or thinks aloud")
    if re.search(INSTRUCT[0], t) or _has(t, INSTRUCT[1:]):
        return Classification(Act.INSTRUCTION, crosses, False, "imperative")
    if question:
        if _has(t, IDEA_ASKED):
            return Classification(Act.BRAINSTORM, crosses, False, "an idea, asked as a question")
        return Classification(Act.QUESTION, crosses, False, "question")
    if _has(t, IDEA):
        return Classification(Act.BRAINSTORM, crosses, False, "offers an idea")
    if _has(t, PROPOSAL):
        return Classification(Act.PROPOSAL, crosses, False, "proposal wording")
    # Downward default: anything unclear is conversation. Nothing is filed, started or decided.
    return Classification(Act.STATEMENT, crosses, False, "default: weakest act")


def boundary_reply(pa_name: str = "PA") -> str:
    return ("Programme design and scheduling are yours. I can research comparable sessions, pull what "
            "worked last time, and record your plan once you've decided. Which would help?")
