# ADR-0019: The work board, plain requests and shared goals

Date: 2026-12-23. Status: accepted (built; the founder reviews in the pull request).

## Context

An audit sent 32 ordinary requests to a fresh system ("find us sponsors", "critique our pitch", "increase our
visibility"). Three did something. The rest were filed on a list that nothing ran, answered with the general status, or
not understood. An approved strategist campaign was written down and then nothing happened. The departments themselves
worked, but only from their own timers and typed commands, and nobody could see where a request had got to.

## Decision

1. **A plain sentence is recognised by rules first** (`app/pa/intents.py`): free, instant and the same every time. Only an
   instruction no rule knows goes to a free model, and its answer counts only if it names something a department can do,
   with its parameters. Thinking aloud, proposals, reports, decisions and "don't" start nothing. Nor does anything that
   plans the founder's own programmes.
2. **One list of work** (`app/workflows/work.py`). A request becomes an item (W12) with an owner, a department and a state.
   The state is never set by hand: it is read from the AI job, the approval card or the hand-off job behind it. "Done"
   means that thing is done. A department's failure is a failed item with its reason, tried twice, then left to a person.
3. **A department offers capabilities** (`app/wiring_work.py`): start, follow, the permission needed, the parameters. They
   call the departments' existing code. There is still one dispatcher, one database, one gate and one router.
4. **A goal is a small chain of items** (G3): the strategist plans in a fixed form, then social, PR and partnerships build
   on the plan, outreach writes to whoever partnerships found, and the analyst compares the numbers. Results pass on as
   data. Every draft still goes to the approval desk. An approved strategist campaign starts one.
5. **One post request is one draft and one approval card**, never a campaign.
6. **What the founder asks Arthur to remember** ("remember: ...") goes into the fact ledger with its source and date and
   into every department's context. A new version of an old one is asked about, not added next to it.
7. **A restart loses nothing**: today's sends against the daily caps, today's AI use against the free limits, strategist
   proposals, undelivered messages and unread notices are saved. A weekly job missed because the computer was off runs
   within three days.
8. **Voice health is asked, not assumed** (`app/router/probe.py`): a local service counts as running only when it answers.
   Listening to a recording has its own thread, so a slow one holds nobody up.
9. **A message for someone with no chat linked** waits on their screen instead of being dropped.

## Consequences

- The rules know English phrasing. Hindi and Hinglish requests depend on the free model.
- A goal always has the same six steps. Choosing the steps per goal can come later, once real goals show what is missing.
- A crash in the second between an email leaving and the state being saved could send that one email again. The same was
  already true of campaign emails.
- `app/wiring_work.py` is long. Each capability is a start and a follow function, side by side.
