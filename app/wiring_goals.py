"""Goals: the steps are chosen for the goal, not always the same six (ADR-0025).

  goal: raise money for tool kits     starts one in plain words
  add grants to G1                    the founder adds a step
  skip W3, retry W3                   leaves one out, or puts it back
"""

from __future__ import annotations

import re
from collections.abc import Callable

from app.departments import goal_steps as steps
from app.pa.speech_acts import boundary_reply, classify
from app.workflows.work import Goal, WorkBoard, WorkItem, WorkStatus

FIXED = ("plan", "measure")
# The founder's own programmes are never a goal for the departments.
PROGRAMMES = re.compile(
    r"\b(?:plan|schedule|organi[sz]e|run|hold|conduct)\b.*\b(?:sessions?|workshops?|classes)\b", re.I
)


def attach_goals(org, board: WorkBoard, numbers: Callable[[], dict]) -> None:
    def cannot() -> set[str]:
        """Steps that could only fail today."""
        return set() if org.planner.archive_photo() is not None else {"week"}  # planned posts need a spare photo

    def by_step(g: Goal) -> dict[str, WorkItem]:
        return {w.step: w for w in board.of_goal(g.id)}

    def rest_of(g: Goal) -> set[str]:
        return steps.left_out(f"{g.title} {g.data.get('brief', '')}")

    def add_step(g: Goal, name: str, person: str) -> WorkItem:
        kind, have = steps.KINDS[name], by_step(g)
        after = [have["plan"].id] if kind.waits else []
        if name == "email" and "partners" in have:
            after.append(have["partners"].id)
        params = steps.params_for(name, g.title, g.data.get("brief", ""))
        if name == "post":
            params["about"] = g.title if g.data.get("brief") else steps.subject(g.title, org.settings.org_name)
        w = board.add(kind.action, kind.title, params, by=person, goal=g.id, step=name, after=after)
        m = have.get("measure")
        if m is not None and m.status is WorkStatus.WAITING:
            m.after.append(w.id)
            m.updated_at = board.clock()
        return w

    def start_goal(title: str, person: str, *, source: str = "chat", plan: dict | None = None) -> Goal:
        """Everything made on the way is a draft, research or a request, never sent."""
        brief = plan["brief"] if plan else ""
        g = board.add_goal(title, person, source=source, data={"numbers": numbers(), "brief": brief})
        # "Why now" is the strategist's argument, not what the campaign does.
        names, about = steps.choose(
            f"{g.title} {re.sub(r'(?m)^Why now:.*$', '', brief)}", not_these=cannot()
        )
        g.data["about"] = about
        board.add("strategist.plan", f"A plan for: {title}", {"goal": brief or title}, by=person, goal=g.id,
                  step="plan")
        for name in names:
            add_step(g, name, person)
        board.add("analyst.measure", "What changed", {}, by=person, goal=g.id, step="measure",
                  after=[w.id for w in board.of_goal(g.id) if w.step != "plan"])
        board.advance()
        org.save_state()
        return g

    org.start_goal = start_goal

    def steps_menu(gid: str) -> str:
        g = board.goals.get(gid)
        return steps.menu(rest_of(g) | cannot()) if g is not None else ""

    org.steps_menu = steps_menu

    def reshape_goal(gid: str, plan: dict) -> None:
        """The strategist's choice. It never undoes what has started or what a person added, or adds what the founder
        ruled out."""
        g, why = board.goals.get(gid), plan.get("steps") or {}
        if g is None or g.status != "active":
            return
        want = steps.settle(list(why), not_these=rest_of(g) | cannot(), write_to=plan.get("write_to", ""))
        if not want:
            return
        added, dropped = [], []
        for name, w in by_step(g).items():
            if name in FIXED or name in want or w.params.get("asked"):
                continue
            if w.status is WorkStatus.WAITING:
                board.cancel(w.id, "the strategist", skip=True)
                w.refs["left_out"] = "yes"
                w.note = "left out: the strategist's plan doesn't need it"
                dropped.append(w)
        # An email somebody asked for still needs the organisations it goes to.
        have = by_step(g)
        for w in list(dropped):
            if w.step == "partners" and "email" in have and have["email"].open:
                board.retry(w.id, "system")
                dropped.remove(w)
        for name in want:
            if name not in have:
                added.append(add_step(g, name, g.by))
            elif have[name].refs.get("left_out"):  # the plan was made again and wants it after all
                board.retry(have[name].id, "the strategist")
                added.append(have[name])
        if added or dropped:
            lines = [f"{g.id} · {g.title}\nThe strategist changed the steps."]
            lines += [f"- Added {w.id} {w.title}" + (f": {why[w.step]}" if why.get(w.step) else "") for w in added]
            lines += [f"- Left out {w.id} {w.title}. Say 'retry {w.id}' to put it back" for w in dropped]
            org.message(g.by or org.founders()[0], "\n".join(lines))

    org.reshape_goal = reshape_goal

    def goal_started(g: Goal) -> str:
        """What to say when a goal starts."""
        rows = board.of_goal(g.id)
        middle = [w for w in rows if w.step not in FIXED]
        first, have = rows[0], {w.step for w in rows}
        more = next((k for k in ("grants", "press", "sponsors") if k not in have), "")
        return (
            f"Started as {g.id}. This looks like it's about {g.data.get('about') or 'one goal'}, so I chose "
            + ", ".join(f"{w.title[0].lower()}{w.title[1:]} ({w.id})" for w in middle)
            + f". The strategist plans it first and may change the steps (after 6 hours with no AI they go on "
            "without it), and the numbers are compared at the end. "
            f"{first.id}: {first.error or first.note or 'under way'}. Every draft comes to you before anything goes "
            f"out. Say '{g.id}' to see where it is, 'skip {middle[-1].id}' to leave a step out"
            + (f", or 'add {more} to {g.id}' to add one." if more else ".")
        )

    org.goal_started = goal_started

    ADD = re.compile(r"^add\s+(?P<what>.{3,40}?)\s+to\s+(?P<id>g\d{1,6})$", re.I)
    SAY = re.compile(r"^goal\s*:\s*(?P<what>.{4,300})$", re.I | re.S)

    def handler(person: str, msg, text: str) -> str | None:
        said = (text or "").strip(" .!")
        m, s = ADD.match(said), SAY.match(said)
        if msg.button_reply or not (m or s):
            return None
        if not org.access.can(person, "decisions.founder"):
            return "Only the founder can start or change something that involves every department."
        if s:
            if classify(s.group("what")).crosses_boundary or PROGRAMMES.search(s.group("what")):
                return boundary_reply()
            g = start_goal(s.group("what"), person)
            org.undo.did(person, "work", f"goal {g.id} started: {g.title}", start=g.id)
            return goal_started(g)
        g, name = board.goals.get(m.group("id").upper()), steps.named(m.group("what"))
        if g is None:
            return f"There's no {m.group('id').upper()}."
        if g.status != "active":
            return f"{g.id} is already {g.status}."
        if not name:
            return "I can add: " + ", ".join(k.title.lower() for k in steps.KINDS.values()) + "."
        have = by_step(g)
        if name in have and not have[name].skipped:
            return f"{g.id} already has that as {have[name].id}."
        # An email needs somebody to go to.
        for n in (["partners"] if name == "email" and "partners" not in have else []) + [name]:
            if n in have:
                board.retry(have[n].id, person)
                w = have[n]
            else:
                w = add_step(g, n, person)
            w.params["asked"] = "yes"
        org.undo.did(person, "work", f"{w.id} added to {g.id}: {w.title}", start=w.id)
        board.advance()
        org.save_state()
        note = f" {w.note[0].upper()}{w.note[1:]}." if w.note else ""
        return f"Added to {g.id} as {w.id}: {w.title.lower()}.{note}"

    org.dispatcher.handlers.append(handler)
