"""Founder decision D5: accounts and permissions are fully modular and A.R.T.H.U.R. manages them from chat.

  new account: Asha | social media lead          -> an account plus an invite code (valid 7 days, used once)
  (Asha sends "join 4F7A2C9B" to the bot from her own Telegram or WhatsApp and is in)
  give Asha: approve routine posts, handle leads -> individual permissions, in plain words
  take from Asha: approve routine posts
  access Asha                                    -> what Asha can do, in plain words
  new role: event lead = view posts, handle leads -> a custom role, usable in 'new account'
  roles                                          -> every role and what it includes
  permissions                                    -> every permission name

Only people with "manage people" can change access. Founder access is never given from chat: "acting
founder" (time-limited) is the way. Everything is audited.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

from app.access.permissions import PERMISSIONS, TEMPLATES, AccessError
from app.core.events import Event

INVITE_DAYS = 7
MAX_JOIN_TRIES = 5

LABELS = {
    "posts.view": "view posts", "posts.draft": "draft posts",
    "posts.upload": "upload their own designs", "posts.approve_routine": "approve routine posts",
    "posts.approve_important": "approve important posts", "posts.autonomy": "change post autonomy",
    "outreach.view": "view outreach", "outreach.edit_templates": "edit email templates",
    "outreach.approve_campaign": "approve email campaigns",
    "opportunities.view": "view opportunities", "opportunities.approve_submission": "approve applications",
    "opportunities.submit": "submit applications",
    "partners.view": "view partners", "partners.manage": "manage partners",
    "money.view": "view money", "money.add_receipt": "add receipts", "money.approve_spend": "approve spending",
    "people.view": "view the team", "people.manage": "manage people",
    "system.view": "view system status", "system.kill_switch": "pause and resume",
    "system.pause_claude_lane": "pause the Claude lane",
    "decisions.founder": "founder decisions",
    "leads.view": "view leads", "leads.handle": "handle leads",
    "social.publish_manual": "post by hand", "accounts.open": "open new accounts",
}
BY_LABEL = {v: k for k, v in LABELS.items()}


def name_key(text: str) -> str:
    return text.strip().lower().replace(" ", "_")


def parse_permissions(text: str) -> tuple[list[str], list[str]]:
    """'approve routine posts, leads.handle' -> (permissions, words not understood)."""
    found, unknown = [], []
    for part in [p.strip().lower() for p in text.replace(" and ", ",").split(",") if p.strip()]:
        perm = part if part in PERMISSIONS else BY_LABEL.get(part)
        if perm is None:
            hits = [k for label, k in BY_LABEL.items() if part in label]
            perm = hits[0] if len(hits) == 1 else None
        (found if perm else unknown).append(perm or part)
    return found, unknown


def attach_accounts(org) -> None:
    state: dict = {"ids": {}, "grants": [], "revoked": [], "roles": {}, "invites": {}, "tries": {}}
    org.accounts = state

    def now() -> datetime:
        return datetime.now(timezone.utc)

    def templates() -> dict[str, set[str]]:
        return {**TEMPLATES, **{k: set(v) for k, v in state["roles"].items()}}

    # -- restore (after the team module, so the founder already exists) -----------------------------
    if org.journal is not None:
        for d in org.journal.records("accounts"):
            for k in ("ids", "roles", "invites"):
                state[k].update(d.get(k, {}))
            state["grants"], state["revoked"] = list(d.get("grants", [])), list(d.get("revoked", []))
        org.dispatcher.team.update(state["ids"])
        for g in state["grants"]:
            try:
                org.access.grant(g["person"], g["permission"], g["by"], reason="from chat")
            except AccessError:
                continue
        for r in state["revoked"]:
            for g in org.access.grants:
                if g.person_id == r["person"] and g.permission == r["permission"]:
                    g.revoked = True
    org.savers.append(lambda journal: journal.put_record(
        "accounts", "state", {k: state[k] for k in ("ids", "grants", "revoked", "roles", "invites")}))

    def can_manage(person: str) -> bool:
        return org.access.can(person, "people.manage")

    def known(name: str) -> bool:
        return name in org.dispatcher.team.values() or any(i["person"] == name for i in state["invites"].values())

    def grant(person: str, name: str, perms: list[str]) -> list[str]:
        done = []
        for p in perms:
            if p == "decisions.founder":
                continue
            if org.access.can(name, p):
                continue
            org.access.grant(name, p, person, reason="from chat")
            state["grants"].append({"person": name, "permission": p, "by": person})
            state["revoked"] = [r for r in state["revoked"] if not (r["person"] == name and r["permission"] == p)]
            done.append(p)
        if done:
            org.audit.record(person, "access.granted", name, "ok", ",".join(done))
        return done

    def describe(name: str) -> str:
        perms = sorted({g.permission for g in org.access.grants if g.person_id == name and g.active(now())})
        if not perms:
            return f"{name} has no permissions."
        return f"{name} can: " + ", ".join(LABELS.get(p, p) for p in perms) + "."

    # -- joining with an invite code -----------------------------------------------------------
    def on_unknown(key: str, msg) -> str | None:
        text = (msg.text or "").strip()
        if not text.lower().startswith(("join ", "/join ", "/start ")):
            return None
        tries = state["tries"].get(key, 0)
        if tries >= MAX_JOIN_TRIES:
            return None
        code = text.split(None, 1)[1].strip().upper()
        inv = state["invites"].get(code)
        if inv is None or datetime.fromisoformat(inv["until"]) < now():
            state["tries"][key] = tries + 1
            org.audit.record(key, "access.join", code[:2] + "…", "refused", "unknown or expired code")
            return "That code didn't work. Ask the person who invited you for a new one."
        del state["invites"][code]
        org.dispatcher.team[key] = inv["person"]
        state["ids"][key] = inv["person"]
        org.team_roles[inv["person"]] = inv["role"]
        org.audit.record(key, "access.joined", inv["person"], "ok", inv["role"])
        org.events.publish(Event(type="team.added", source="accounts",
                                 payload={"person": inv["person"], "role": inv["role"]}))
        org.tell_founders(f"{inv['person']} joined with their invite ({inv['role'].replace('_', ' ')}).")
        org.save_state()
        return (f"Welcome, {inv['person'].replace('_', ' ').title()}! I'm A.R.T.H.U.R., Anantam's assistant. "
                f"You're set up as {inv['role'].replace('_', ' ')}. Send 'help' to see what I can do, "
                "or 'dashboard' for your sign-in link.")

    org.dispatcher.on_unknown = on_unknown

    # -- chat commands ---------------------------------------------------------------------
    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip()
        if low in ("roles", "permissions"):
            if not org.access.can(person, "people.view"):
                return None
            if low == "permissions":
                return "Permissions: " + ", ".join(sorted(LABELS.values())) + "."
            return "Roles:\n" + "\n".join(
                f"- {r.replace('_', ' ')}: " + ", ".join(sorted(LABELS.get(p, p) for p in perms))
                for r, perms in sorted(templates().items()) if r != "founder")
        if low.startswith("access "):
            if not org.access.can(person, "people.view"):
                return None
            return describe(name_key(text[7:]))
        # "give Asha: handle leads" is about access; "give me honest feedback" is not.
        managing = low.startswith(("new account:", "new role:")) or (
            low.startswith(("give ", "take from ")) and ":" in low and not re.match(r"give (me|us|them)\b", low))
        if not managing:
            return None
        if not can_manage(person):
            return "Only someone who manages people can change accounts and permissions."
        if low.startswith("new account:"):
            name, _, role = text.split(":", 1)[1].partition("|")
            name, role = name_key(name), name_key(role or "volunteer")
            if not name:
                return "Format: new account: Name | role (say 'roles' to see them)."
            if role == "founder":
                return "Founder access can't be given from chat. Use 'acting founder: Name until 15/12'."
            if role not in templates():
                return f"There's no role called {role.replace('_', ' ')}. Say 'roles', or make one with 'new role:'."
            if name in org.dispatcher.team.values():
                return f"{name} already has an account. Use 'give {name}: ...' to change what they can do."
            grant(person, name, sorted(templates()[role]))
            code = secrets.token_hex(4).upper()
            state["invites"][code] = {"person": name, "role": role,
                                      "until": (now() + timedelta(days=INVITE_DAYS)).isoformat()}
            org.team_roles[name] = role
            org.save_state()
            return (f"Account made for {name} ({role.replace('_', ' ')}). Send them this; it works once, for "
                    f"{INVITE_DAYS} days:\n\nMessage the Anantam bot on Telegram and send: join {code}\n\n"
                    f"Once they've joined, they can ask me for 'dashboard' to sign in.")
        if low.startswith("new role:"):
            body = text.split(":", 1)[1]
            role, _, perm_text = body.partition("=")
            role = name_key(role)
            perms, unknown = parse_permissions(perm_text)
            if not role or not perms or unknown:
                return ("Format: new role: event lead = view posts, handle leads. "
                        + (f"I didn't understand: {', '.join(unknown)}. " if unknown else "")
                        + "Say 'permissions' for the list.")
            if role in TEMPLATES or "decisions.founder" in perms:
                return "That role name is taken, or it includes founder decisions, which no role can."
            state["roles"][role] = sorted(perms)
            org.audit.record(person, "access.role_created", role, "ok", ",".join(perms))
            org.save_state()
            return f"Role {role.replace('_', ' ')} made: " + ", ".join(LABELS[p] for p in perms) + "."
        if low.startswith("give "):
            name, _, perm_text = text[5:].partition(":")
            name = name_key(name)
            perms, unknown = parse_permissions(perm_text)
            if not known(name):
                return f"{name} doesn't have an account. Make one with 'new account: Name | role'."
            if unknown or not perms:
                return (f"I didn't understand: {', '.join(unknown) or 'which permission'}. "
                        "Say 'permissions' for the list.")
            if "decisions.founder" in perms:
                return "Founder decisions can't be given from chat. Use 'acting founder' for a period."
            grant(person, name, perms)
            org.save_state()
            return describe(name)
        if low.startswith("take from "):
            name, _, perm_text = text[10:].partition(":")
            name = name_key(name)
            perms, unknown = parse_permissions(perm_text)
            if unknown or not perms:
                return (f"I didn't understand: {', '.join(unknown) or 'which permission'}. "
                        "Say 'permissions' for the list.")
            if name in org.founders() and name != person:
                return "A founder's access can't be changed from chat."
            n = 0
            for g in org.access.grants:
                if g.person_id == name and g.permission in perms and not g.revoked:
                    g.revoked = True
                    n += 1
            state["revoked"] += [{"person": name, "permission": p} for p in perms]
            state["grants"] = [g for g in state["grants"] if not (g["person"] == name and g["permission"] in perms)]
            org.audit.record(person, "access.revoked", name, "ok", ",".join(perms))
            org.save_state()
            return (f"Removed {n} permission(s). " if n else "They didn't have that. ") + describe(name)
        return None

    org.dispatcher.handlers.append(handler)
