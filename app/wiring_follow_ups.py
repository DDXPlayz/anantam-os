"""Follow-up posts: a message that one post kept small gets a post of its own (ADR-0033).

A post's plan says when it needs one ("we're back" was a small line under "Happy New Year"). Once that post is approved,
Arthur tells whoever asked for it, remembers it, drafts it a day ahead like any post asked for in chat, and plans its
time. The draft comes for approval like every other post: nothing here can publish.

  follow-ups                    what is coming
  drop the follow-up            forget it (also a button, and "undo" brings it back)
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, time, timedelta, timezone

from app.channels.senders import Button
from app.workflows.approvals import ApprovalStatus
from app.workflows.scheduler import IST, Job

LIST = re.compile(r"^(?:(?:show|list|what are|what's)\s+)?(?:me\s+)?(?:the |my )?follow[\s-]?ups?(?: posts?)?$", re.I)
DROP = re.compile(r"^(?:drop|cancel|forget|skip|delete)\s+(?:the |that |my )?follow[\s-]?up(?: post)?"
                  r"(?:\s+(?P<n>\d{1,2}))?$", re.I)
AHEAD = timedelta(hours=24)            # drafted this long before its time
LEAST = timedelta(hours=8)             # Claude has six hours to write it, and a person needs time to look


def attach_follow_ups(org) -> None:
    items: dict[str, dict] = {}        # id -> {"person", "message", "of", "after", "at", "status", ...}
    if org.journal is not None:
        for d in org.journal.records("follow_up_post"):
            items[d["id"]] = d
    org.savers.append(lambda journal: [journal.put_record("follow_up_post", i, f) for i, f in items.items()])
    org.follow_ups = items

    def post_time() -> time:
        learned = getattr(getattr(org, "planner", None), "post_time", None)
        return learned() if learned else time(18, 30)

    def moment(day) -> datetime:
        return datetime.combine(day, post_time(), IST)

    def say_when(f: dict) -> str:
        return f"{datetime.fromisoformat(f['at']).astimezone(IST):%a %d %b, %H:%M}"

    def coming(person: str) -> list[dict]:
        return sorted((f for f in items.values() if f["status"] == "waiting" and f["person"] == person),
                      key=lambda f: f["at"])

    def on_approved(e) -> None:
        d = org.studio._draft_for(e.payload.get("request"))
        want = ((d or {}).get("plan") or {}).get("follow_up")
        if not want or d["follows"] or any(f["of"] == d["id"] and f["status"] != "taken back" for f in items.values()):
            return
        planned = org.planner.schedule.get(e.payload["request"])
        first = datetime.fromisoformat(planned) if planned else datetime.now(timezone.utc)
        fid = secrets.token_hex(4)
        f = items[fid] = {
            "id": fid, "person": d["by"], "message": want["message"], "why": want["why"], "of": d["id"],
            "after": d["headline"], "channel": d["channel"], "status": "waiting",
            "post": e.payload["request"],
            "at": moment(first.astimezone(IST).date() + timedelta(days=want["in_days"])).isoformat()}
        org.message(f["person"], f"\"{f['after']}\" needs a follow-up post: \"{f['message']}\". Why: {f['why']}.\n"
                    f"I'll draft it the day before and plan it for {say_when(f)}. It comes to you for approval first.",
                    [Button(f"fdrop:{fid}", "Don't make it")])
        org.save_state()

    def due(now: datetime) -> int:
        n = 0
        for f in items.values():
            at = datetime.fromisoformat(f["at"])
            if f["status"] != "waiting" or at - now > AHEAD:
                continue
            r = org.desk.requests.get(f["post"])
            if r is not None and r.status is not ApprovalStatus.APPROVED:      # the first post was pulled back
                if r.status is not ApprovalStatus.PENDING:
                    f["status"] = "taken back"
                continue
            while at - now < LEAST:                            # the computer was off: the next day it can still make
                at = moment(at.astimezone(IST).date() + timedelta(days=1))
            f["at"], f["status"] = at.isoformat(), "drafted"
            org.save_state()                                   # first: a crash never drafts it twice
            f["request"] = org.start_post(f["person"], f["message"], f["channel"], follows=f["of"],
                                          post_at=at.astimezone(timezone.utc).isoformat())[0]
            org.message(f["person"], f"I'm drafting the follow-up to \"{f['after']}\" now: \"{f['message']}\". It is "
                        f"planned for {say_when(f)}, and it waits for your yes.")
            n += 1
        if n:
            org.save_state()
            org.deliver()
        return n

    def drop(person: str, f: dict) -> str:
        before = {f["id"]: dict(f)}
        f["status"] = "dropped"
        org.undo.did(person, "rows", f"follow-up dropped: {f['message'][:100]}", store="follow_up", before=before,
                     after={f["id"]: dict(f)})
        org.save_state()
        return f"Dropped the follow-up post: \"{f['message']}\"."

    def drop_of(did: str) -> None:
        """The post it follows was taken back. Approving that again brings it back."""
        for f in items.values():
            if f["of"] == did and f["status"] == "waiting":
                f["status"] = "taken back"

    def handler(person: str, msg, text: str) -> str | None:
        b = msg.button_reply or ""
        if b.startswith("fdrop:"):
            f = items.get(b.partition(":")[2])
            if f is None or f["person"] != person or f["status"] != "waiting":
                return "That follow-up isn't waiting any more. If it has been drafted, it's with your approvals."
            return drop(person, f)
        clean = re.sub(r"\s+", " ", text or "").strip(" .!?/")
        mine = coming(person)
        if b or not clean:
            return None
        if LIST.match(clean) and (mine or "post" in clean.lower()):
            return "\n".join(f"{i}. {say_when(f)}: \"{f['message']}\", after \"{f['after']}\""
                             for i, f in enumerate(mine, 1)) or "No follow-up posts are waiting."
        m = DROP.match(clean)
        if m is None or (not mine and "post" not in clean.lower()):
            return None
        if not mine:
            return "No follow-up posts are waiting."
        n = int(m.group("n") or 0)
        if not n and len(mine) > 1:
            return "Which one? " + "; ".join(f"{i}. \"{f['message'][:60]}\"" for i, f in enumerate(mine, 1))
        if n > len(mine):
            return "I don't have that number. Say 'follow-up posts'."
        return drop(person, mine[(n or 1) - 1])

    org.send_follow_ups, org.drop_follow_ups_of = due, drop_of
    org.events.subscribe("approval.approved", on_approved)
    org.scheduler.add(Job("follow_up_posts", time(0, 0), due, every=timedelta(minutes=30)))
    org.dispatcher.handlers.insert(0, handler)
