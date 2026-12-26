"""The outbound gate: every post, email, pitch or application passes here before it leaves.

Checks, in order: kill switches, generated-media rule, do-not-contact, facts (verified and at the
claimed level), media permissions per person and platform, approval for the risk tier, daily caps.
"""
from __future__ import annotations

import enum
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from app.access.permissions import AccessControl
from app.core.events import AuditLog
from app.core.facts import ClaimLevel, FactStore, Status

PLATFORM_SCOPE = {
    "instagram": "social", "youtube": "social", "linkedin": "social", "x": "social",
    "facebook": "social", "website": "website", "newsletter": "website", "press": "press",
}


class Result(str, enum.Enum):
    ALLOW = "allow"
    HOLD = "hold"      # needs approval, or a cap or switch is in the way; can proceed later
    DENY = "deny"      # must change before it can ever go


@dataclass
class Decision:
    result: Result
    reasons: list[str] = field(default_factory=list)
    needs: str | None = None   # the permission that would let it through, if any

    @property
    def allowed(self) -> bool:
        return self.result is Result.ALLOW


@dataclass
class ConsentRecord:
    person_id: str
    scopes: set[str]                 # subset of {"internal", "website", "social", "press"}
    name_allowed: bool = False
    valid_to: date | None = None
    is_minor: bool = False


@dataclass
class OutboundAction:
    kind: str                         # "post", "email", "pitch", "application", "message"
    channel: str                      # "instagram", "email", ...
    tier: int = 2                     # 1 routine, 2 standard, 3 escalate
    approver: str | None = None       # person who approved this instance, if any
    template: str | None = None       # for Tier 1 posts: the approved template used
    fact_claims: dict[str, ClaimLevel] = field(default_factory=dict)  # fact id -> level the text claims
    people_in_media: list[str] = field(default_factory=list)
    unidentified_faces: int = 0       # detected faces not linked to any person (treated as no consent)
    names_shown: list[str] = field(default_factory=list)
    generated_media_on_activity: bool = False
    recipient: str | None = None      # organisation or contact id for emails and pitches
    campaign_id: str | None = None


class Gate:
    def __init__(self, facts: FactStore, access: AccessControl, audit: AuditLog, *,
                 consents: dict[str, ConsentRecord] | None = None,
                 do_not_contact: set[str] | None = None,
                 caps: dict[str, int] | None = None,
                 kill_switches: set[str] | None = None,
                 autonomous_templates: set[str] | None = None,
                 approved_campaigns: set[str] | None = None) -> None:
        self.facts = facts
        self.access = access
        self.audit = audit
        self.consents = consents or {}
        self.do_not_contact = do_not_contact or set()
        self.caps = caps or {"post": 5, "email": 50, "pitch": 10}
        self.kill_switches = kill_switches if kill_switches is not None else set()
        self.autonomous_templates = autonomous_templates or set()
        self.approved_campaigns = approved_campaigns or set()
        self._sent: dict[tuple[str, date], int] = defaultdict(int)

    # ---------------------------------------------------------------
    def check(self, a: OutboundAction, today: date | None = None, *, ignore_switches: bool = False,
              ignore_caps: bool = False) -> Decision:
        """ignore_switches=True answers 'could this go out, and who must approve?' while paused, so drafts and
        approvals keep collecting; the actual send always checks the switches. ignore_caps=True is for a second copy
        of something already counted (the same post cross-posted to another platform)."""
        today = today or datetime.now(timezone.utc).date()
        d = self._check(a, today, frozenset() if ignore_switches else frozenset(self.kill_switches),
                        ignore_caps=ignore_caps)
        self.audit.record(a.approver or "policy", f"gate.{a.kind}", a.channel, d.result.value,
                          "; ".join(d.reasons))
        return d

    def record_sent(self, a: OutboundAction, today: date) -> None:
        self._sent[(a.kind, today)] += 1

    def sent_counts(self) -> list[list]:
        """[kind, ISO day, count] for the last few days: saved, so a restart can't reset a daily cap."""
        recent = sorted({d for _, d in self._sent}, reverse=True)[:3]
        return [[k, d.isoformat(), n] for (k, d), n in self._sent.items() if d in recent and n]

    def load_sent(self, counts: list[list]) -> None:
        for kind, day, n in counts:
            self._sent[(kind, date.fromisoformat(day))] = int(n)

    # ---------------------------------------------------------------
    def _check(self, a: OutboundAction, today: date, switches: frozenset[str] = frozenset(), *,
               ignore_caps: bool = False) -> Decision:
        if "all_outbound" in switches:
            return Decision(Result.HOLD, ["kill switch: all outbound paused"])
        if a.kind == "post" and "publishing" in switches:
            return Decision(Result.HOLD, ["kill switch: publishing paused"])
        if a.kind in ("email", "pitch") and "outreach" in switches:
            return Decision(Result.HOLD, ["kill switch: outreach paused"])

        if a.generated_media_on_activity:
            return Decision(Result.DENY, ["generated media cannot illustrate a real activity"])

        if a.recipient and a.recipient in self.do_not_contact:
            return Decision(Result.DENY, ["recipient is on the do-not-contact list"])

        fact_problems = self._check_facts(a)
        if fact_problems:
            return Decision(Result.DENY, fact_problems)

        consent_problems = self._check_media(a, today)
        if consent_problems:
            return Decision(Result.DENY, consent_problems)

        approval = self._check_approval(a)
        if approval is not None:
            return approval

        cap = None if ignore_caps else self.caps.get(a.kind)
        if cap is not None and self._sent[(a.kind, today)] >= cap:
            return Decision(Result.HOLD, [f"daily cap of {cap} {a.kind}s reached"])

        return Decision(Result.ALLOW, ["all checks passed"])

    def _check_facts(self, a: OutboundAction) -> list[str]:
        problems = []
        for fact_id, claimed in a.fact_claims.items():
            try:
                f = self.facts.get(fact_id)
            except KeyError:
                problems.append(f"unknown fact {fact_id}")
                continue
            if not self.facts.is_current(fact_id):
                problems.append(f"fact {fact_id} has been superseded")
            elif f.status is not Status.VERIFIED:
                problems.append(f"fact '{f.kind}' is {f.status.value}, not verified")
            elif f.claim_level is not None and claimed > f.claim_level:
                problems.append(f"claim at {claimed.name} exceeds evidence at {f.claim_level.name}")
        return problems

    def _check_media(self, a: OutboundAction, today: date) -> list[str]:
        problems = []
        scope = PLATFORM_SCOPE.get(a.channel, "social")
        if a.unidentified_faces:
            problems.append(f"{a.unidentified_faces} face(s) not linked to consent: blur or remove")
        for person in a.people_in_media:
            c = self.consents.get(person)
            if c is None:
                problems.append(f"no media permission for {person}: blur or remove")
                continue
            if c.valid_to and today > c.valid_to:
                problems.append(f"media permission for {person} has expired")
            elif scope not in c.scopes:
                problems.append(f"permission for {person} does not cover {scope}")
        for person in a.names_shown:
            c = self.consents.get(person)
            if c is None or not c.name_allowed:
                problems.append(f"name of {person} may not be shown")
        return problems

    def _check_approval(self, a: OutboundAction) -> Decision | None:
        if a.kind == "post":
            if a.tier == 1:
                if a.template and a.template in self.autonomous_templates:
                    return None
                return self._need(a, "posts.approve_routine")
            if a.tier == 2:
                return self._need(a, "posts.approve_important")
            return self._need(a, "decisions.founder")
        if a.kind in ("email", "pitch"):
            if a.campaign_id and a.campaign_id in self.approved_campaigns:
                return None
            return self._need(a, "outreach.approve_campaign")
        if a.kind == "application":
            return self._need(a, "opportunities.approve_submission")
        return self._need(a, "decisions.founder")

    def _need(self, a: OutboundAction, permission: str) -> Decision | None:
        if a.approver and self.access.can(a.approver, permission):
            return None
        return Decision(Result.HOLD, [f"needs approval by someone with '{permission}'"], needs=permission)
