"""Talking to the PA on the dashboard, by voice or text (handoff tasks A to C; ADR-0007).

The signed-in person is the sender: their own chat identity is used, never a field from the page. Every message
goes through the same dispatcher as Telegram, in the same turn order. The review loop only ever acts on the
one item it has just read out, and only on a whole command ("approved"), never on a word inside a sentence.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.identity.assurance import need_strong
from app.pa.wake import split_wake
from app.workflows.approvals import action_label

TEXT_PER_MINUTE = 30
VOICE_PER_MINUTE = 10
PAGES_PER_MINUTE = 10
MAX_AUDIO = 5 * 1024 * 1024
REVIEW_IDLE = timedelta(minutes=15)
# Too big to approve after a short summary: an email batch is read on screen; standing and policy-level
# approvals (and founder-only items) are read back and need a second word.
SCREEN_ONLY = {"email_batch"}
READ_BACK = {"mandate", "autonomy", "pipeline", "campaign"}
CONFIRM = re.compile(r"confirm(?:ed)?")

START = re.compile(r"(?:(?:what(?:'s| is| are)?|whats|show me|start|let'?s do)\s+)?(?:my |the )?(?:reviews?|approvals)"
                   r"(?: please)?|what(?:'s| is|s) waiting(?: for me)?|"
                   r"(?:approved?|accept|reject)(?: (?:it|this|that|them|all|everything|all of them))?(?: please)?")
APPROVE = re.compile(r"(?:yes[, ]+)?approved?(?: it| this| that)?")
REJECT = re.compile(r"reject(?:ed)?(?: it| this| that)?")
SKIP = re.compile(r"skip(?: it| this| that)?(?: one)?|next(?: one)?|later")
STOP = re.compile(r"stop(?: the)?(?: review)?|that'?s all|exit(?: the)? review|enough")
READ = re.compile(r"read(?: me)?(?: it| this| that)?(?: all| out| in full)?|read the whole (?:thing|one)")
REWORK = re.compile(r"(?:get (?:this|it|that) reworked|(?:rework|redo|change)(?: it| this| that)?)(?![a-z])"
                    r"[\s,:;.\-]*(.*)", re.I | re.S)
# "Shall I bring all 3 up?" (the brief) -> "yes": on the dashboard that starts the review, one item at a time.
BRING_UP = re.compile(r"(?:yes|yeah|yep|sure|go ahead)(?:,? please)?|(?:yes,? )?(?:bring|show) (?:them|it|all(?: \d+)?)"
                      r"(?: up)?(?:,? please)?|show me")
GOOD_MORNING = re.compile(r"good morning\b.{0,20}")

PANELS = (("pipeline", re.compile(r"\b(leads?|sponsor\w*|pipeline|funnel)\b")),
          ("mailbox", re.compile(r"\b(mail\w*|inbox|replies)\b")),
          ("todo", re.compile(r"\b(to.?dos?|my jobs|tasks)\b")))


def command(text: str) -> str:
    """Lower case, no end punctuation: the form commands are matched against, whole."""
    return re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip(" .,!?")


@dataclass
class Review:
    current: str | None = None
    skipped: set[str] = field(default_factory=set)
    awaiting_note: bool = False
    confirming: bool = False
    seen_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class Talk:
    reviews: dict[str, Review] = field(default_factory=dict)
    hits: dict[tuple[str, str], list[datetime]] = field(default_factory=dict)

    def allow(self, person: str, kind: str, limit: int, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        recent = [t for t in self.hits.get((person, kind), []) if now - t < timedelta(minutes=1)]
        ok = len(recent) < limit
        if ok:
            recent.append(now)
        self.hits[(person, kind)] = recent
        return ok

    # Everything below runs with the floor (app/core/floor.py).
    def handle(self, state, person: str, text: str) -> dict:
        chat = self._chat(state, person)
        _, said = split_wake(text, state.dispatcher.pa_name)
        said = said or "hi"
        cmd = command(said)
        review = self.reviews.get(person)
        if review is not None and datetime.now(timezone.utc) - review.seen_at > REVIEW_IDLE:
            self._end(state, person)
            review = None
        if review is not None:
            review.seen_at = datetime.now(timezone.utc)
            out = self._review_step(state, person, chat, review, said, cmd)
            if out is not None:
                return out
        bring_up = (BRING_UP.fullmatch(cmd) and state.dispatcher.desk is not None
                    and not self._open_question(state, person, chat) and self._waiting(state, person, Review()))
        if (START.fullmatch(cmd) or bring_up) and state.dispatcher.desk is not None:
            if bring_up:
                state.dispatcher.last_question.pop(person, None)
            self._end(state, person)
            self.reviews[person] = Review()
            return self._next(state, person, [])
        replies, buttons = self._dispatch(state, chat, text=text)
        org = state.org
        if GOOD_MORNING.fullmatch(cmd) and org is not None:
            from app.pa.brief import compose
            data = org.brief_data(person, datetime.now(timezone.utc))
            replies.append(compose(data, model_available=data.system_mode == "Full"))
        name = next((n for n, pattern in PANELS if pattern.search(cmd)), None)
        return self._answer(state, person, replies, buttons, self._panel(state, person, name))

    def button(self, state, person: str, button: str) -> dict:
        chat = self._chat(state, person)
        replies, buttons = self._dispatch(state, chat, button=button)
        review = self.reviews.get(person)
        if review is not None and button.partition(":")[2] == review.current:
            if button.startswith("changes:"):
                review.awaiting_note = True
            else:
                return self._next(state, person, replies)
        return self._answer(state, person, replies, buttons)

    @staticmethod
    def _chat(state, person: str) -> str:
        """The person's chat key for the dispatcher. Someone who signed in to the dashboard is on the team by that
        sign-in (only the founder's setup and invites make accounts), so no TEAM_IDS line is needed to talk here:
        a "dashboard:<person>" key stands in until they link Telegram or WhatsApp. Nothing is ever sent to it."""
        team = state.dispatcher.team
        chat = next((k for k, v in team.items() if v == person and not k.startswith("dashboard:")), None)
        if chat is None:
            chat = f"dashboard:{person}"
            team[chat] = person
        return chat

    def _dispatch(self, state, chat: str, text: str = "", button: str | None = None):
        channel, sender = chat.split(":", 1)
        msg = InboundMessage(channel, sender, text=text, button_reply=button)
        before = {id(m) for m in state.outbox.messages}
        org, person = getattr(state, "org", None), state.dispatcher.team.get(chat, "")
        old = {n.id for n in org.notices.items} if org is not None else set()
        with state.in_turn(channel, sender):
            reply = state.answer(msg)
        me = threading.get_ident()                        # what others wrote to this chat meanwhile still goes there
        mine = [m for m in state.outbox.messages
                if id(m) not in before and (m.channel, m.to) == (channel, sender) and m.by == me]
        taken = {id(m) for m in mine}
        state.outbox.messages = [m for m in state.outbox.messages if id(m) not in taken]
        state.deliver()                                   # everything meant for other people goes out
        replies = ([reply] if reply else []) + [m.text for m in mine]
        buttons = [[b.id, b.title] for m in mine for b in m.buttons]
        if org is not None:                               # nobody to send to: said here, in the conversation itself
            for n in [n for n in org.notices.of(person, unread=True) if n.id not in old]:
                n.read = True
                replies.append(n.text)
                buttons += n.buttons
        return replies, buttons

    @staticmethod
    def _open_question(state, person: str, chat: str) -> bool:
        """Is a yes/no still owed to another question (a decision read back, a head count)? Then "yes" is its."""
        d = state.dispatcher
        asked = d.last_question.get(person)
        if asked is None or asked[0] == "show_waiting":
            return False
        if asked[0] == "intake":
            return chat in d.pending_intake and d.expecting(person, "intake", hours=72)
        if asked[0] == "upcoming" and chat not in d.pending_upcoming:
            return False
        return d.expecting(person, asked[0])

    # -- review loop ------------------------------------------------------------
    def _waiting(self, state, person: str, review: Review) -> list:
        desk = state.dispatcher.desk
        return sorted((r for r in desk.pending()
                       if desk.access.can(person, r.needs) and r.id not in review.skipped),
                      key=lambda r: r.created_at)

    def _end(self, state, person: str) -> None:
        review = self.reviews.pop(person, None)
        desk = state.dispatcher.desk
        if review is not None and review.awaiting_note:
            desk.awaiting_note.pop(person, None)
            state.dispatcher.last_question.pop(person, None)

    def _next(self, state, person: str, replies: list[str]) -> dict:
        review = self.reviews[person]
        waiting = self._waiting(state, person, review)
        review.awaiting_note = review.confirming = False
        if not waiting:
            left = len(review.skipped)
            self._end(state, person)
            done = f"That's the review. {left} skipped, still waiting." if left else "Nothing else is waiting."
            return self._answer(state, person, replies + [done], panel={"title": "Review", "items": []})
        r = waiting[0]
        review.current = r.id
        text = " ".join(str(r.draft).split())
        brief = text if len(text) <= 280 else text[:280].rsplit(" ", 1)[0] + "… The rest is beside us."
        line = (f"{len(waiting)} waiting. {action_label(r.action)}: "
                f"{brief}\nApproved, rework, or skip?")
        return self._answer(state, person, replies + [line], panel=self._review_panel(waiting))

    def _review_step(self, state, person: str, chat: str, review: Review, said: str, cmd: str) -> dict | None:
        """One command about the item just read. None = not a review command: treat it as conversation."""
        desk = state.dispatcher.desk
        rid = review.current
        if STOP.fullmatch(cmd) or (review.awaiting_note and cmd == "cancel"):
            self._end(state, person)
            return self._answer(state, person, ["Review closed."], panel={"title": "Review", "items": []})
        if review.awaiting_note:
            replies, _ = self._dispatch(state, chat, text=said)
            return self._next(state, person, replies)
        if rid is None:
            return None
        item = desk.requests.get(rid)
        if APPROVE.fullmatch(cmd) or (review.confirming and CONFIRM.fullmatch(cmd)):
            need_strong("approving")                      # before anything here moves on: the same words work after it
        confirming, review.confirming = review.confirming, False       # anything but "confirm" drops it
        if confirming and CONFIRM.fullmatch(cmd):
            replies, _ = self._dispatch(state, chat, button=f"approve:{rid}")
            return self._next(state, person, replies)
        if APPROVE.fullmatch(cmd) and item is not None:
            if item.action.kind in SCREEN_ONLY:
                return self._answer(state, person, [
                    "I won't approve an email batch by voice. Read every email in the card under Waiting for "
                    "approval and approve it there (reload if you don't see it). Or say rework, reject or skip."])
            if item.action.kind in READ_BACK or item.action.tier >= 3:
                review.confirming = True
                head = (str(item.draft).strip().splitlines() or [""])[0][:240]
                return self._answer(state, person, [
                    f"This is a bigger one: {head} Say confirm to approve it. Anything else leaves it waiting."])
        if SKIP.fullmatch(cmd):
            review.skipped.add(rid)
            return self._next(state, person, [])
        if READ.fullmatch(cmd) and item is not None:
            return self._answer(state, person, [str(item.draft)[:3000]])
        for pattern, verb in ((APPROVE, "approve"), (REJECT, "reject")):
            if pattern.fullmatch(cmd):
                replies, _ = self._dispatch(state, chat, button=f"{verb}:{rid}")
                return self._next(state, person, replies)
        rework = REWORK.fullmatch(said.strip())
        if rework:
            replies, _ = self._dispatch(state, chat, button=f"changes:{rid}")
            if desk.awaiting_note.get(person) != rid:
                return self._next(state, person, replies)
            note = rework.group(1).strip()
            if len(note) > 2:
                more, _ = self._dispatch(state, chat, text=note)
                return self._next(state, person, more)
            review.awaiting_note = True
            return self._answer(state, person, replies)
        return None

    # -- what the page shows ------------------------------------------------------
    @staticmethod
    def _review_panel(waiting: list) -> dict:
        return {"title": "Review", "items": [
            {"title": f"{r.action.kind.replace('_', ' ')} · {r.action.channel}", "current": i == 0,
             "body": str(r.draft)[:6000] if i == 0 else str(r.draft)[:120]} for i, r in enumerate(waiting[:20])]}

    @staticmethod
    def _panel(state, person: str, name: str | None) -> dict | None:
        if name is None:
            return None
        from app.dashboard.views import snapshot
        s = snapshot(state, person)                       # the same permission checks as the page itself
        if name == "pipeline":
            items = [{"title": k.replace("_", " "), "body": str(v)} for k, v in s.leads.items()]
            items += [{"title": row, "body": ""} for row in (s.lead_rows or [])]
            return {"title": "Pipeline", "items": items}
        if name == "mailbox":
            return {"title": "Mailbox", "items": [{"title": f"{t} ({len(rows)})", "body": "\n".join(rows[:8])}
                                                  for t, _, rows in (s.mailbox or [])]}
        return {"title": "To do", "items": [{"title": j["title"], "body": j["why"]} for j in s.jobs]}

    def _answer(self, state, person: str, replies: list[str], buttons: list | None = None,
                panel: dict | None = None) -> dict:
        return {"messages": [r for r in replies if r], "buttons": buttons or [], "panel": panel,
                "review": person in self.reviews,
                "confirm": person in self.reviews and self.reviews[person].confirming}
