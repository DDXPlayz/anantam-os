"""Team and safety controls from chat. Roles are templates, never hard-coded people.

  team                                         -> who's on the team and their roles
  team add: Asha | telegram:123456 | social_media_lead
  team remove: Asha
  acting founder: Meera until 15/12            -> all founder permissions for a period (delegation)
  pause posting | pause outreach | pause everything | resume       (kill switches)
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone

from app.access.permissions import TEMPLATES, AccessError
from app.core.events import Event
from app.identity.assurance import need_strong
from app.pa.reminders import parse_new_date

IST = timezone(timedelta(hours=5, minutes=30))
SWITCHES = {"posting": "publishing", "outreach": "outreach", "everything": "all_outbound",
            "all": "all_outbound"}


def attach_team(org) -> None:
    org.team_roles = {}                        # person -> template (for listing)

    def restore() -> None:
        if org.journal is None:
            return
        for d in org.journal.records("team"):
            for key, person in d.get("ids", {}).items():
                org.dispatcher.team[key] = person
            for person, template in d.get("roles", {}).items():
                already = any(g.person_id == person for g in org.access.grants)
                founder = (org.founders() or [None])[0]
                if template in TEMPLATES and template != "founder" and not already and founder:
                    org.access.apply_template(person, template, founder)
                org.team_roles[person] = template
            org.gate.kill_switches.update(d.get("switches", []))
        for d in org.journal.records("delegation"):
            if d.get("revoked"):
                continue
            until = datetime.fromisoformat(d["until"])
            if until > datetime.now(timezone.utc):
                org.access.delegate_all(d["from"], d["to"], valid_from=datetime.fromisoformat(d["from_at"]),
                                        valid_to=until)

    added: dict[str, str] = {}                # chat key -> person, for people added from chat

    def save(journal) -> None:
        journal.put_record("team", "chat", {"ids": added, "roles": {p: t for p, t in org.team_roles.items()
                                                                     if p in added.values()},
                                            "switches": sorted(org.gate.kill_switches)})

    org.savers.append(save)

    def handler(person: str, msg, text: str) -> str | None:
        low = text.lower().strip()
        if low in ("team", "/team"):
            if not org.access.can(person, "people.view"):
                return None
            people = sorted(set(org.dispatcher.team.values()))
            return "Team:\n" + "\n".join(f"- {p}: {org.team_roles.get(p, _role_of(org, p))}" for p in people)
        if low.startswith("team add:"):
            if not org.access.can(person, "people.manage"):
                return "Only someone who manages people can add team members."
            parts = [p.strip() for p in text.split(":", 1)[1].split("|")]
            if len(parts) != 3 or parts[2] not in TEMPLATES or ":" not in parts[1]:
                return ("Format: team add: Name | telegram:123456 | role\nRoles: "
                        + ", ".join(sorted(t for t in TEMPLATES if t != "founder")))
            name, key, template = parts[0].lower().replace(" ", "_"), parts[1].lower(), parts[2]
            if template == "founder":
                return "Founder access can't be given from chat. Use 'acting founder' for a period instead."
            org.dispatcher.team[key] = name
            added[key] = name
            org.access.apply_template(name, template, person)
            org.team_roles[name] = template
            org.events.publish(Event(type="team.added", source="team", payload={"person": name, "role": template}))
            org.save_state()
            return f"Added {name} as {template.replace('_', ' ')}. They can message me now; 'help' shows them how."
        if low.startswith("team remove:"):
            if not org.access.can(person, "people.manage"):
                return "Only someone who manages people can remove team members."
            name = text.split(":", 1)[1].strip().lower().replace(" ", "_")
            if name in org.founders():
                return "A founder can't be removed from chat."
            n = org.access.revoke_all(name, person)
            for k in [k for k, p in org.dispatcher.team.items() if p == name]:
                org.dispatcher.team.pop(k)
                added.pop(k, None)
            org.team_roles.pop(name, None)
            org.events.publish(Event(type="team.removed", source="team", payload={"person": name}))
            org.save_state()
            return f"Removed {name}: {n} permission(s) revoked; they can no longer use the PA."
        if low.startswith("acting founder:"):
            if not org.access.can(person, "decisions.founder"):
                return "Only a founder can hand over founder access."
            body = text.split(":", 1)[1]
            name, _, until_text = body.partition(" until ")
            name = name.strip().lower().replace(" ", "_")
            today = datetime.now(IST).date()
            until = parse_new_date(until_text.lower(), today)
            if not name or until is None or until < today:
                return "Format: acting founder: Name until 15/12"
            if name not in org.dispatcher.team.values():
                return f"{name} isn't on the team yet. Add them first with 'team add:'."
            start = datetime.now(timezone.utc)
            end = datetime.combine(until + timedelta(days=1), time(0, 0), IST).astimezone(timezone.utc)
            try:
                org.access.delegate_all(person, name, valid_from=start, valid_to=end)
            except AccessError as exc:
                return f"Couldn't delegate: {exc}"
            if org.journal is not None:
                org.journal.put_record("delegation", f"{name}-{start:%Y%m%d%H%M}",
                                       {"from": person, "to": name, "from_at": start.isoformat(),
                                        "until": end.isoformat()})
            org.events.publish(Event(type="team.delegated", source="team",
                                     payload={"to": name, "until": until.isoformat()}))
            return (f"{name} is acting founder until the end of {until:%a %d %b}: they can approve everything "
                    "you can. It ends automatically.")
        if (low.startswith("pause ") and not low.startswith("pause mandate")) or low in ("resume", "unpause",
                                                                                    "resume everything"):
            if not org.access.can(person, "system.kill_switch"):
                return "Only someone with the pause switch can do that."
            if low.startswith("pause "):
                what = low.split(" ", 1)[1].strip()
                switch = SWITCHES.get(what)
                if switch is None:
                    return "Say: pause posting, pause outreach or pause everything."
                before = sorted(org.gate.kill_switches)
                org.gate.kill_switches.add(switch)
                if switch not in before:
                    org.undo.did(person, "switches", f"paused {what}", before=before,
                                 after=sorted(org.gate.kill_switches))
                org.events.publish(Event(type="system.paused", source="team", payload={"switch": switch}))
                org.save_state()
                return (f"Paused {what}. Nothing in that area goes out until you say 'resume'. "
                        "Drafts and approvals keep collecting.")
            if org.gate.kill_switches:
                org.undo.did(person, "switches", "resumed everything", before=sorted(org.gate.kill_switches), after=[])
            org.gate.kill_switches.clear()
            org.events.publish(Event(type="system.resumed", source="team", payload={}))
            org.save_state()
            return "Resumed. Anything approved and held will go out on the next run."
        return None

    restore()
    org.dispatcher.handlers.append(handler)


# What a session that began with a face may not do by typing it (ADR-0023). Approvals are checked on the desk itself.
CONFIRM_FIRST = re.compile(
    r"\s*/?(?:(?:resume|unpause)\b|team (?:add|remove)\b|acting founder\b|new (?:account|role)\b|"
    r"(?:give|take from) .*:|delete photos\b|consent\s*:)", re.I | re.S)


def attach_confirmation(org) -> None:
    def handler(person: str, msg, text: str) -> str | None:
        if not msg.button_reply and CONFIRM_FIRST.match(text):
            need_strong("a change to who can do what, or to what goes out")
        return None
    org.dispatcher.handlers.insert(0, handler)


def _role_of(org, person: str) -> str:
    perms = {g.permission for g in org.access.grants if g.person_id == person and g.active(datetime.now(timezone.utc))}
    best = next((t for t, p in sorted(TEMPLATES.items(), key=lambda kv: -len(kv[1])) if p and p <= perms), None)
    return best.replace("_", " ") if best else "custom"
