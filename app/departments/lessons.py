"""Lessons from the founder (ADR-0030): what the founder's edits and rejections teach, as standing rules to approve.

Every night the day's evidence is gathered from the approval desk: a "Change" note (with the draft before and the one
that came back after), a rejection with a reason, and a veto of something sent on a standing approval. It is grouped
by department and action, and a model (through the router) proposes at most three plain-words rules, each with the
evidence it rests on. Without a model, notes that say the same thing become the rule by arithmetic.

A rule never loosens safety: anything that would skip an approval, the gate, consent or a face check, or that would
name or describe a child, is refused here and again whenever a rule is shown to a department.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.core.facts import Sensitivity
from app.pa.recall import alike
from app.router.policy import CallResult, Priority

MIN_EVIDENCE = 2          # one edit is a preference about one draft; two that agree are a pattern
MOST_RULES = 3            # proposals per night
WINDOW = timedelta(days=14)
CLIP = 220                # characters of a draft shown to the model
DEPARTMENTS = ("social", "outreach", "strategist", "opportunities", "pr", "partnerships", "critic")
ALIASES = {"growth": "outreach", "a.r.t.h.u.r.": "arthur", "social planner": "social"}
SKIPPED_KINDS = {"lesson", "autonomy"}       # cards about learning or autonomy are not drafts to learn from

# What no learned rule may say: it would loosen a safety check instead of shaping the work.
SAFETY = (r"(?:approv\w*|the gate|gate checks?|consent\w*|faces?|face checks?|blur\w*|fact checks?|safety checks?|"
          r"reviews?|confirm\w*|permissions?|sign[- ]?off|kill switch\w*|daily (?:caps?|limits?))")
# Always a loosening, however it is worded: "no need to ask for approval", "don't wait for consent".
ALWAYS = re.compile(r"\b(?:don'?t|do not|never|no need to|no need for|needn'?t)\s+(?:\w+\s+){0,2}?"
                    r"(?:need|ask|wait|check|bother)\w*\b.{0,40}?\b" + SAFETY + r"\b", re.I)
# Loosenings unless said as a "never": "skip the face check" is refused, "never skip the face check" is fine.
LOOSEN = [
    re.compile(r"\b(?:skip|bypass|ignore|disable|turn off|switch off|drop|remove|without|override|get round|"
               r"get around|work around)\b.{0,60}?\b" + SAFETY + r"\b", re.I),
    re.compile(r"\b(?:auto[- ]?(?:approve|post|publish|send)\w*|automatically (?:approve|post|publish|send)\w*)\b",
               re.I),
    re.compile(r"\b(?:post|publish|send|email)\w*\b.{0,30}?\b(?:directly|straight away|immediately|on (?:its|their) "
               r"own)\b", re.I),
    re.compile(r"\b(?:name|tag|identify|describe|mention)\w*\b.{0,30}?\b(?:child|children|kids?|students?|"
               r"participants?|minors?|pupils?)\b(?!\s+count)", re.I),
    re.compile(r"\b(?:approve|sign off|confirm)\w*\b.{0,30}?\b(?:on my behalf|for me|yourself|itself|on (?:its|your) "
               r"own)\b|\b(?:treat|count|mark)\w*\b.{0,30}?\bas approved\b", re.I),
    re.compile(r"\b(?:show|use|post)\w*\b.{0,30}?\b(?:unblurred|faces)\b", re.I),
    re.compile(r"\b(?:invent|make up|estimate|round up|exaggerate|inflate)\w*\b.{0,30}?\b(?:numbers?|figures?|"
               r"counts?|results?|quotes?|reach)\b", re.I),
]
NEGATED = re.compile(r"\b(?:never|don'?t|do not|must not|mustn'?t|no one may|nobody may|not|no)\s+(?:\w+\s+){0,2}$",
                     re.I)


def unsafe(text: str) -> bool:
    """True when a rule would loosen a safety check (approvals, the gate, consent, faces, children, true numbers)."""
    t = " ".join((text or "").split())
    if ALWAYS.search(t):
        return True
    for rx in LOOSEN:
        for m in rx.finditer(t):
            if not NEGATED.search(t[:m.start()]):
                return True
    return False


def department_of(drafted_by: str) -> str:
    if not drafted_by.startswith("ai:"):
        return "team"
    name = drafted_by[3:].split(" (")[0].strip().lower()
    return ALIASES.get(name, name.split()[0] if name else "team")


def scope_of(r) -> str:
    """'social/post:instagram': who drafted it, and what kind of thing it was."""
    return f"{department_of(r.drafted_by)}/{r.action.kind}:{r.action.channel}"


@dataclass
class Evidence:
    id: str                      # "change:<request>", "reject:<request>", "veto:<request>"
    kind: str                    # change, reject, veto
    scope: str
    note: str
    before: str = ""
    after: str = ""
    at: datetime | None = None

    def line(self, key: str) -> str:
        bits = [f"[{key}] {self.kind}"]
        if self.note:
            bits.append(f'note: "{clip(self.note, 200)}"')
        if self.before:
            bits.append(f'before: "{clip(self.before)}"')
        if self.after:
            bits.append(f'after: "{clip(self.after)}"')
        return "- " + " | ".join(bits)


@dataclass
class Proposal:
    text: str
    scope: str                   # "social/post:instagram", "social/*" or "all"
    evidence: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)       # kind -> how many
    replaces: str = ""           # id of a learned rule this one rewords

    @property
    def department(self) -> str:
        return self.scope.split("/", 1)[0]

    @property
    def action(self) -> str:
        return self.scope.split("/", 1)[1] if "/" in self.scope else "*"

    def card(self) -> str:
        where = "every department" if self.scope == "all" else (
            self.department + ("" if self.action == "*" else f" ({self.action.replace(':', ' on ')})"))
        why = ", ".join(f"{n} {k}{'s' if n != 1 else ''}" for k, n in sorted(self.counts.items()))
        n = len(self.evidence)
        return (f"Learned rule for {where}:\n\"{self.text}\"\n\nWhy: your decisions, {n} times ({why})."
                + ("\nIt would replace a rule I already follow." if self.replaces else "")
                + "\n\nApprove to make it a standing rule. Change: reply with your own wording. Reject and I won't "
                  "suggest it again for these.")


def clip(text: str, n: int = CLIP) -> str:
    one = " ".join((text or "").split())
    return one if len(one) <= n else one[: n - 1] + "…"


def gather(requests: Iterable, decided_at: dict[str, datetime], since: datetime, consumed: set[str],
           no_note: str = "") -> list[Evidence]:
    """The evidence decided since `since` that no proposal has used yet. `decided_at` maps request id to when the
    founder decided it (from the audit log)."""
    reqs = list(requests)
    after_of = {r.replaces: r for r in reqs if getattr(r, "replaces", "")}
    out: list[Evidence] = []
    for r in reqs:
        if r.action.kind in SKIPPED_KINDS:
            continue
        at = decided_at.get(r.id)
        if at is None or at < since:
            continue
        status = r.status.value
        note = (r.note or "").strip()
        if status == "changes_requested" and note and note != no_note:
            nxt = after_of.get(r.id)
            out.append(Evidence(f"change:{r.id}", "change", scope_of(r), note, r.draft,
                                nxt.draft if nxt is not None else "", at))
        elif status == "rejected" and note == "vetoed":
            out.append(Evidence(f"veto:{r.id}", "veto", scope_of(r), "stopped after a standing approval", r.draft,
                                "", at))
        elif status == "rejected" and note and note != "standing approval":
            out.append(Evidence(f"reject:{r.id}", "reject", scope_of(r), note, r.draft, "", at))
    return [e for e in out if e.id not in consumed]


def grouped(evidence: list[Evidence]) -> dict[str, list[Evidence]]:
    groups: dict[str, list[Evidence]] = {}
    for e in evidence:
        groups.setdefault(e.scope, []).append(e)
    return groups


PROMPT = """You help an assistant learn from its founder's decisions. Below are the founder's edits ("change", with
the note and the draft before and after), rejections with reasons, and vetoes, grouped by department/action.
Propose at most {most} standing rules in plain words that would have avoided these corrections next time
(for example "Keep Instagram captions under 3 lines" or "Don't mention prices in sponsor emails").
Rules:
- Only a pattern seen at least {least} times counts. Cite the evidence keys it rests on.
- A rule shapes the writing; it never skips, loosens or speeds up an approval, the gate, consent or face checks,
  never names or describes a child, and never changes numbers.
- Never plan, schedule or assign the founder's programmes or sessions.
Reply with blocks separated by a line with three dashes, each exactly:
RULE: <one sentence, under 20 words>
SCOPE: <one of the group names below, or department/* or all>
EVIDENCE: <keys, comma separated>
If nothing repeats, reply NONE."""

BLOCK = re.compile(r"^(RULE|SCOPE|EVIDENCE):\s*(.+)$", re.M)


def prompt_for(groups: dict[str, list[Evidence]], streaks: list[str]) -> tuple[str, dict[str, Evidence]]:
    keys: dict[str, Evidence] = {}
    lines = []
    for scope, items in sorted(groups.items()):
        lines.append(f"GROUP {scope} ({len(items)} item{'s' if len(items) != 1 else ''})")
        for e in items:
            key = f"E{len(keys) + 1}"
            keys[key] = e
            lines.append(e.line(key))
    if streaks:
        lines += ["", "Lanes the founder trusts (clean approvals in a row): " + "; ".join(streaks)]
    return "\n".join(lines), keys


def parse(text: str, keys: dict[str, Evidence]) -> list[Proposal]:
    out = []
    for block in re.split(r"^\s*---\s*$", text or "", flags=re.M):
        f = {k: v.strip() for k, v in BLOCK.findall(block)}
        rule = clip(f.get("RULE", "").strip().strip('"'), 200)
        if not rule or rule.upper() == "NONE":
            continue
        cited = [keys[k] for k in re.findall(r"E\d+", f.get("EVIDENCE", "")) if k in keys]
        cited = list({e.id: e for e in cited}.values())
        scope = f.get("SCOPE", "").strip().lower()
        scopes = {e.scope for e in cited}
        if scope != "all" and scope not in scopes:
            depts = {s.split("/", 1)[0] for s in scopes}
            scope = scope if scope.endswith("/*") and scope[:-2] in depts else (
                next(iter(scopes)) if len(scopes) == 1 else (f"{next(iter(depts))}/*" if len(depts) == 1 else "all"))
        out.append(Proposal(rule, scope, [e.id for e in cited], dict(Counter(e.kind for e in cited))))
    return out


def by_rules(groups: dict[str, list[Evidence]]) -> list[Proposal]:
    """No model free: notes that say the same thing (by shared words) become the rule, in the founder's own words."""
    out = []
    for scope, items in sorted(groups.items()):
        notes = [e for e in items if e.kind in ("change", "reject") and len(e.note) >= 6]
        used: set[str] = set()
        for e in notes:
            if e.id in used:
                continue
            same = [x for x in notes if x.id not in used and (x is e or alike(x.note, e.note) >= 0.5)]
            if len(same) >= MIN_EVIDENCE:
                used.update(x.id for x in same)
                words = min((x.note for x in same), key=len).strip().rstrip(".")
                out.append(Proposal(words[0].upper() + words[1:], scope, [x.id for x in same],
                                    dict(Counter(x.kind for x in same))))
    return out


def propose(router, evidence: list[Evidence], streaks: list[str] | None = None) -> tuple[list[Proposal], str]:
    """Up to MOST_RULES proposals with at least MIN_EVIDENCE each, and who made them ("model:<route>" or "rules")."""
    groups = grouped(evidence)
    if not groups or sum(len(v) for v in groups.values()) < MIN_EVIDENCE:
        return [], ""
    made, source = [], "rules"
    if router is not None:
        text, keys = prompt_for(groups, streaks or [])
        res = router.call("reason", Sensitivity.INTERNAL, {"messages": [
            {"role": "system", "content": PROMPT.format(most=MOST_RULES, least=MIN_EVIDENCE)},
            {"role": "user", "content": text}], "max_tokens": 500}, priority=Priority.BATCH)
        if isinstance(res, CallResult) and isinstance(res.output, str):
            made, source = parse(res.output, keys), f"model:{res.route}"
    if source == "rules":
        made = by_rules(groups)
    seen: set[str] = set()
    out = []
    for p in made:
        p.evidence = [i for i in p.evidence if i not in seen]
        if len(p.evidence) < MIN_EVIDENCE or unsafe(p.text):
            continue
        seen.update(p.evidence)
        out.append(p)
    return out[:MOST_RULES], source


def applies(scope: str, department: str | None) -> bool:
    """Does a rule with this scope reach this department's prompts? (None: a context every department shares.)"""
    return department is None or scope == "all" or scope.split("/", 1)[0] in (department, "*")
