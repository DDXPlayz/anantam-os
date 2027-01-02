"""Customisable access control (Final Architecture, section 7.2).

Nothing is hard-coded per person: people receive permissions through grants, optionally
time-limited (delegation). Default deny. Some actions do not exist at all, because the
founder's programme work is outside the AOS (section 4 of the Blueprint).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

PERMISSIONS = {
    "posts.view", "posts.draft", "posts.approve_routine", "posts.approve_important",
    "posts.upload",                               # put in finished designs of their own; no photo library
    "posts.autonomy",
    "outreach.view", "outreach.edit_templates", "outreach.approve_campaign",
    "opportunities.view", "opportunities.approve_submission",
    "partners.view", "partners.manage",
    "money.view", "money.add_receipt", "money.approve_spend",
    "people.view", "people.manage",
    "system.view", "system.kill_switch", "system.pause_claude_lane",
    "decisions.founder",      # strategy, mission, Tier 3 content, policies
    "leads.view", "leads.handle",                 # see leads; take over the final conversation
    "opportunities.submit",                       # do the sign-up / submission hand-offs
    "social.publish_manual",                      # the phone step for reels with trending audio
    "accounts.open",                              # open a new platform account the AOS prepared
}

# These actions are deliberately absent from the system. Asking for them is always refused.
NON_EXISTENT_ACTIONS = {
    "founder.create_task", "founder.schedule_programme", "founder.assign_session",
    "founder.set_availability", "programme.plan_delivery",
}

TEMPLATES: dict[str, set[str]] = {
    "founder": set(PERMISSIONS),
    "co_founder": PERMISSIONS - {"decisions.founder", "system.kill_switch"},
    "co_manager": {"posts.view", "posts.approve_routine", "outreach.view", "partners.view",
                   "opportunities.view", "money.view", "people.view", "system.view",
                   "leads.view", "leads.handle", "opportunities.submit", "accounts.open"},
    "designer": {"posts.view", "posts.upload"},
    "social_media_lead": {"posts.view", "posts.draft", "posts.upload", "posts.approve_routine",
                          "social.publish_manual", "accounts.open"},
    "finance_lead": {"money.view", "money.add_receipt"},
    "volunteer": {"posts.view"},
    "adviser": {"opportunities.view", "partners.view"},
}


def _utc(dt: datetime | None) -> datetime:
    return dt or datetime.now(timezone.utc)


@dataclass
class Grant:
    person_id: str
    permission: str
    granted_by: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    reason: str = ""
    revoked: bool = False

    def active(self, at: datetime) -> bool:
        if self.revoked:
            return False
        if self.valid_from and at < self.valid_from:
            return False
        if self.valid_to and at >= self.valid_to:
            return False
        return True


class AccessError(Exception):
    pass


@dataclass
class AccessControl:
    grants: list[Grant] = field(default_factory=list)

    def grant(self, person_id: str, permission: str, granted_by: str, *,
              valid_from: datetime | None = None, valid_to: datetime | None = None,
              reason: str = "") -> Grant:
        if permission not in PERMISSIONS:
            raise AccessError(f"unknown permission: {permission}")
        # Only someone who can manage people may grant.
        if not self.can(granted_by, "people.manage"):
            raise AccessError(f"{granted_by} may not grant permissions")
        g = Grant(person_id, permission, granted_by, valid_from, valid_to, reason)
        self.grants.append(g)
        return g

    def bootstrap_founder(self, person_id: str) -> list[Grant]:
        """The very first grant set, done once at setup. Refused once anyone holds access."""
        if self.grants:
            raise AccessError("bootstrap is only allowed on an empty access table")
        self.grants = [Grant(person_id, p, "bootstrap", reason="initial founder")
                       for p in sorted(TEMPLATES["founder"])]
        return list(self.grants)

    def apply_template(self, person_id: str, template: str, granted_by: str, **window) -> list[Grant]:
        if not self.grants and template == "founder" and person_id == granted_by:
            return self.bootstrap_founder(person_id)
        return [self.grant(person_id, p, granted_by, **window) for p in sorted(TEMPLATES[template])]

    def delegate_all(self, from_person: str, to_person: str, *, valid_from: datetime,
                     valid_to: datetime) -> list[Grant]:
        """'Acting founder' for a period, for example while the founder travels."""
        held = {g.permission for g in self.grants if g.person_id == from_person and g.active(valid_from)}
        return [self.grant(to_person, p, from_person, valid_from=valid_from, valid_to=valid_to,
                           reason="delegation") for p in sorted(held)]

    def revoke_all(self, person_id: str, by: str) -> int:
        if not self.can(by, "people.manage"):
            raise AccessError(f"{by} may not revoke access")
        n = 0
        for g in self.grants:
            if g.person_id == person_id and not g.revoked:
                g.revoked = True
                n += 1
        return n

    def set_exact(self, person_id: str, permissions: set[str], by: str = "identity") -> None:
        """Make a person's standing access exactly this set (dashboard accounts, app/identity). The caller has
        already checked that the change is allowed. Time-limited delegations ("acting founder") are kept."""
        now = _utc(None)
        held = set()
        for g in self.grants:
            if g.person_id != person_id or not g.active(now) or g.reason == "delegation":
                continue
            if g.permission in permissions:
                held.add(g.permission)
            else:
                g.revoked = True
        for p in sorted((permissions & PERMISSIONS) - held):
            self.grants.append(Grant(person_id, p, by, reason="dashboard account"))

    def can(self, person_id: str, permission: str, at: datetime | None = None) -> bool:
        if permission in NON_EXISTENT_ACTIONS:
            return False
        at = _utc(at)
        return any(g.person_id == person_id and g.permission == permission and g.active(at)
                   for g in self.grants)

    def holders(self, permission: str, at: datetime | None = None) -> list[str]:
        """People who currently hold a permission (for example, who to send an approval card to)."""
        at = _utc(at)
        return sorted({g.person_id for g in self.grants
                       if g.permission == permission and g.active(at)
                       and permission not in NON_EXISTENT_ACTIONS})
