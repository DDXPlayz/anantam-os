"""Speech-act classification for the founder's messages (Blueprint V2.2, section 8).

A fast rule layer runs first (English, Hindi and Hinglish). A model may refine later, but the
rules below already enforce the two safety properties:
  1. ambiguity resolves downward (brainstorm before exploration, proposal before decision);
  2. requests that would make the AOS plan or schedule the founder's programmes are flagged.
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


@dataclass
class Classification:
    act: Act
    crosses_boundary: bool = False
    needs_readback: bool = False
    reason: str = ""


def _has(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text) for p in patterns)


DECISION = [r"\bdecided\b", r"\bdecision\b", r"\bfinal(ise|ize|ized|ised)?\b", r"\bapprove(d)?\b",
            r"\bgo ahead\b", r"\bconfirmed\b", r"\bpakka\b", r"\bfix (kar|kr) do\b"]
COMMITMENT = [r"\btell .+ (we'?ll|we will|that we)\b", r"\bconfirm (to|with) \w+", r"\bpromise\b",
              r"\bcommit\b", r"\bbata do .+ (aayenge|karenge)\b"]
PROPOSAL = [r"\blet'?s\b", r"\bwe should\b", r"\bshall we\b", r"\bkarte hain\b", r"\bkarenge\b"]
BRAINSTORM = [r"\bthinking\b", r"\bmaybe\b", r"\bwhat if\b", r"\bidea\b", r"\bsoch (raha|rahi|rhe)\b",
              r"\bshayad\b", r"\bcould we\b", r"\bkya pata\b"]
EXPLORE = [r"\blook into\b", r"\bresearch\b", r"\bfind out\b", r"\bexplore\b", r"\bcheck (if|whether)\b",
           r"\bpata (karo|kar)\b", r"\bdekho (ki|kya)\b"]
INSTRUCT = [r"^(please )?(draft|write|send|make|create|prepare|post|schedule the post|remind|add|"
            r"remove|pause|give)\b", r"\b(bana do|bhej do|likh do|kar do|daal do)\b"]
REPORT = [r"\b(ho gaya|hogaya|ho gya|done today|we did|conducted|held|happened)\b",
          r"\b(cancel(led)?|postponed|nahi hua|cancel ho gaya)\b",
          r"\b(session|workshop|class|event|visit|demo|programme|program|training)\b[^?]*"
          r"\b(done|over|finished|completed|went well|khatam)\b",
          r"\b(done|finished|completed)\b[^?]*\b\d{1,4}\s*(kids|students|children|bachche|bacche)\b"]
QUESTION_START = r"^(what|how|when|where|who|why|which|did|do|does|is|are|can|kya|kab|kaise|kitne|kaun)\b"

# The AOS never plans, schedules or assigns the founder's real-world work.
BOUNDARY = [r"\bplan (the|my|our) (workshop|session|event|programme|program)\b",
            r"\bschedule (my|our|the) (sessions?|workshops?|events?|week)\b",
            r"\b(design|create) (the )?(session|lesson) plan\b",
            r"\bwhen should i (run|do|conduct)\b", r"\bassign me\b",
            r"\b(book|arrange) (the )?(venue|room|bus|transport)\b"]


def classify(message: str, *, has_media: bool = False) -> Classification:
    t = message.strip().lower()
    crosses = _has(t, BOUNDARY)

    if has_media or _has(t, REPORT):
        return Classification(Act.REPORT, crosses, False, "report or media")
    if _has(t, COMMITMENT):
        return Classification(Act.COMMITMENT, crosses, True, "external commitment")
    # A decision needs an explicit marker; "let's" alone is only a proposal.
    if _has(t, DECISION) and not _has(t, BRAINSTORM):
        return Classification(Act.DECISION, crosses, True, "explicit decision marker")
    if _has(t, EXPLORE):
        return Classification(Act.EXPLORATION, crosses, False, "asks for research")
    if re.search(INSTRUCT[0], t) or _has(t, INSTRUCT[1:]):
        return Classification(Act.INSTRUCTION, crosses, False, "imperative")
    if t.endswith("?") or re.search(QUESTION_START, t):
        if _has(t, BRAINSTORM):
            return Classification(Act.BRAINSTORM, crosses, False, "speculative question")
        return Classification(Act.QUESTION, crosses, False, "question")
    if _has(t, PROPOSAL):
        return Classification(Act.PROPOSAL, crosses, False, "proposal wording")
    # Downward default: anything unclear is treated as thinking aloud.
    return Classification(Act.BRAINSTORM, crosses, False, "default: weakest act")


def boundary_reply(pa_name: str = "PA") -> str:
    return ("Programme design and scheduling are yours. I can research comparable sessions, pull what "
            "worked last time, and record your plan once you've decided. Which would help?")
