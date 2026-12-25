# ADR-0021: Everyday talk, and faults that stay small

Date: 2026-12-25. Status: accepted (built; the founder reviews in the pull request). ADR-0020 belongs to the social
pipeline branch.

## Context

Arthur was used the way a person would use it, and broken on purpose. Two things stood out. One fault could take much
more down with it: a bug in one message stopped Telegram until a restart, and one missing photo lost every message
waiting to be sent. And ordinary sentences ("remind me in 20 minutes", "actually it was 45 kids", "approve it") were
misread, filed as ideas, or answered with the whole status.

## Decision

1. **A fault costs one item, never the queue.** The Telegram loop, the inbox reader, the event log and delivery each
   catch a failure per message, record it for `health`, and go on. A message a chat app refuses for good is shown on the
   screens instead of being tried for ever. A message delivered to us twice is handled once.
2. **Nothing is cut short silently.** Long chat messages are split. An approval card must be readable in full before its
   buttons, so on WhatsApp the text goes first and a short card follows.
3. **Open questions survive a restart**, so "yes" means what it meant before.
4. **A person waiting for AI waits at most 40 seconds** (20 for each provider). Batch work keeps the long limits.
5. **Times are understood by rules** (`app/pa/when.py`). A reminder with no time in it is asked about, never guessed.
6. **`app/wiring_everyday.py` runs after every department's commands** and before a model or the ideas list. It answers
   from the records, corrects a head count, changes or schedules the newest draft and passes jobs to the team.
7. **Approving in words approves nothing.** "Approve it" brings up the cards. ADR-0007 stands: only a tap on the card, or
   a yes to the item just read out, approves.
8. **"I can't" is said plainly**: no phone calls, no messages to people outside the team, no weather, no undo. (Undo came
   with ADR-0023.)
9. **"All good" is not said while things are unconnected.** `health` lists what was never set up, and the desktop shows
   the same status word as the phone.

## Consequences

- A corrected head count withdraws the waiting draft that used the old one. A post already approved is only warned about.
- If the computer dies between an email leaving and the save, that email can go out a second time. Not solved.
- One worker still handles all messages in order, so a slow AI answer holds up other people for up to 40 seconds.
