"""Graduated autonomy (ADR-0005): A.R.T.H.U.R. earns standing approvals from a clean track record.

A "lane" is one kind of routine work, such as routine Instagram posts. Every founder decision on it is
counted. After THRESHOLD approvals in a row without changes, the founder is asked once: "Can I do these
myself?" With a yes (a grant):
- each new item is approved under the grant, sent to the founder as a heads-up with a Stop button, and goes
  out only after the veto window;
- the gate still checks facts, consent, caps and kill switches for every item;
- VETO_LIMIT stops within a grant's recent items end the grant, and the founder is told;
- the founder can take any lane back to manual at any time.

Only Tier 1 posts can become autonomous. Emails, applications, mandates, money and anything Tier 2 or 3
always need a person.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from app.gate.outbound import OutboundAction

THRESHOLD = 10          # approvals in a row without changes before asking
VETO_LIMIT = 2          # stops among the last RECENT autonomous items that end a grant
RECENT = 10
VETO_HOURS = 2.0        # heads-up time before an autonomous item goes out

LANE_LABEL = {"post:instagram": "routine Instagram posts", "post:linkedin": "routine LinkedIn posts",
              "post:x": "routine X posts", "post:facebook": "routine Facebook posts",
              "post:youtube": "routine YouTube Shorts", "email:batch": "daily email batches"}


def lane_of(action: OutboundAction) -> str | None:
    if action.kind == "post" and action.tier == 1:
        return f"post:{action.channel}"
    if action.kind == "email_batch":
        return "email:batch"
    return None


def label(lane: str) -> str:
    return LANE_LABEL.get(lane, lane.replace(":", " "))


@dataclass
class Grant:
    lane: str
    granted_by: str
    granted_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    veto_hours: float = VETO_HOURS
    outcomes: dict[str, str] = field(default_factory=dict)  # request id -> "ok" | "veto", oldest first
    sent: int = 0


@dataclass
class Autonomy:
    streak: dict[str, int] = field(default_factory=dict)       # lane -> clean approvals in a row
    grants: dict[str, Grant] = field(default_factory=dict)
    asked: dict[str, str] = field(default_factory=dict)        # proposal request id -> lane
    declined: dict[str, int] = field(default_factory=dict)     # lane -> streak at which the founder said no

    # -- learning from decisions -----------------------------------------------------
    def decided(self, lane: str, clean: bool) -> None:
        self.streak[lane] = self.streak.get(lane, 0) + 1 if clean else 0

    def ready(self, lane: str) -> bool:
        """Time to ask? Never twice at once, and after a 'no' only after another full clean run."""
        n = self.streak.get(lane, 0)
        if lane in self.grants or lane in self.asked.values() or n < THRESHOLD:
            return False
        return n >= self.declined.get(lane, 0) + THRESHOLD if lane in self.declined else True

    def card(self, lane: str) -> str:
        n = self.streak.get(lane, 0)
        if lane == "email:batch":
            parts = [f"Standing approval for {label(lane)}",
                     f"Your last {n} daily email batches were approved without a single change. Can I send each "
                     f"day's emails under your approved campaigns without asking first?",
                     f"How it works: every evening you still get the batch as a heads-up with a Stop button; it "
                     f"sends the next morning. Caps, opt-outs, do-not-contact and pause all stay on. If you stop "
                     f"{VETO_LIMIT} of the next {RECENT}, I go back to asking. Say 'manual' any time.",
                     "New campaigns and new pitches always still come to you for approval."]
            return "\n\n".join(parts)
        parts = [f"Standing approval for {label(lane)}",
                 f"Your last {n} {label(lane)} were approved without a single change. Can I publish "
                 f"{label(lane)} myself from now on?",
                 f"How it works: each one still comes to you first as a heads-up with a Stop button and goes "
                 f"out {VETO_HOURS:g} hours later (or at its planned time). The safety checks stay on: facts, "
                 f"consent, blurred faces, daily caps, pause. If you stop {VETO_LIMIT} of the next {RECENT}, "
                 f"I go back to asking. Say 'manual' any time to take it back.",
                 "Important posts (results, wins, anything with new claims), new campaigns and applications "
                 "always still come to you for approval."]
        return "\n\n".join(parts)

    # -- grants -------------------------------------------------------------------
    def grant(self, lane: str, person: str) -> Grant:
        g = Grant(lane, person)
        self.grants[lane] = g
        return g

    def revoke(self, lane: str) -> bool:
        self.streak[lane] = 0
        return self.grants.pop(lane, None) is not None

    def covering(self, action: OutboundAction) -> Grant | None:
        lane = lane_of(action)
        return self.grants.get(lane) if lane else None

    def outcome(self, lane: str, rid: str, vetoed: bool) -> bool:
        """Record how an autonomous item went. True if the grant just ended because of too many stops."""
        g = self.grants.get(lane)
        if g is None:
            return False
        g.outcomes.pop(rid, None)
        g.outcomes[rid] = "veto" if vetoed else "ok"
        while len(g.outcomes) > RECENT:
            g.outcomes.pop(next(iter(g.outcomes)))
        if vetoed and list(g.outcomes.values()).count("veto") >= VETO_LIMIT:
            self.revoke(lane)
            return True
        return False

    # -- persistence --------------------------------------------------------------
    def to_dict(self) -> dict:
        return {"streak": self.streak, "grants": {k: asdict(g) for k, g in self.grants.items()},
                "asked": self.asked, "declined": self.declined}

    @classmethod
    def from_dict(cls, d: dict) -> Autonomy:
        return cls(streak=dict(d.get("streak", {})),
                   grants={k: Grant(**g) for k, g in d.get("grants", {}).items()},
                   asked=dict(d.get("asked", {})), declined=dict(d.get("declined", {})))

    def summary(self) -> str:
        lines = []
        for lane, g in self.grants.items():
            stops = list(g.outcomes.values()).count("veto")
            lines.append(f"- {label(lane)}: on my own since {g.granted_at[:10]} (granted by {g.granted_by}); "
                         f"{g.sent} sent, {stops} stopped recently")
        for lane, n in sorted(self.streak.items()):
            if lane not in self.grants and n:
                lines.append(f"- {label(lane)}: {n} of {THRESHOLD} clean approvals so far")
        if not lines:
            return ("Everything still comes to you for approval. After 10 routine posts in a row approved "
                    "without changes, I'll ask whether I can handle them myself.")
        return "What I do on my own:\n" + "\n".join(lines) + "\n\nSay 'manual' to take everything back."
