# ADR-0025: Goals choose their own steps

Date: 2026-12-25. Status: accepted (built; the founder reviews in the pull request). Changes point 4 of ADR-0019.

## Context

Every goal ran the same six steps. "Raise money for tool kits" wrote to schools and never looked for a sponsor or a
grant; "grow our Instagram followers" sent emails. With no AI connected the plan never came, so nothing after it moved.

## Decision

1. **One short list of steps** (`app/departments/goal_steps.py`): feedback, a week of posts, one post, press ideas,
   organisations to contact, an email to them, sponsors, grants. Each is a capability the work board already had. A plan
   comes first and a count of what changed comes last, always.
2. **Rules choose first**, from the goal's own words, so a goal starts sensibly without AI. The founder is told which
   steps and why.
3. **The strategist's plan chooses again**, only from that list, at most five. It can leave out a step that hasn't
   started, never one that has or one the founder added. A changed list is told to the founder once, with how to put a
   step back. A plan that names no step keeps the rules' choice.
4. **The founder's words win.** "No press" or "without emails" rules a step out for the rules and the strategist alike.
   `add grants to G1`, `skip W3` and `retry W3` change it later.
5. **Steps that need no plan start at once**: feedback, grants, and the request to write to sponsors.
6. **A plan no AI has taken after 6 hours is passed over** (the wait a post request already has). The steps then work
   from the founder's own words.
7. **A step that could only fail isn't offered**: a week of planned posts needs a spare face-safe photo.

Unchanged: every draft and request goes to the approval desk, and nothing here plans sessions or programmes.

## Consequences

- The rules know English words. Another language gets the default (a post and press ideas) until the strategist chooses.
- Press ideas, research and pitches still need an AI: without one they wait and say so.
- The strategist's choice has only been tested with scripted answers, not a real model.
