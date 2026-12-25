# ADR-0023: Emails leave once, nobody waits for someone else's AI, undo, and what a face can't do

Date: 2026-12-25. Status: accepted (built; the founder reviews in the pull request). Builds on ADR-0012 (sign-in) and
ADR-0021 (reliability). ADR-0022, 0024 and 0025 belong to sibling branches.

## Context

Four weak points were left on the founder's list:

1. A power cut between sending an email and saving the lead made the next run send it again.
2. Everything ran on one thread in order, so one slow AI answer held every other message up for as long as 40 seconds.
3. "Undo" only explained that it couldn't.
4. A video or a mask can pass a face check on an ordinary camera, and that session could approve posts and emails.

## Decision

1. **An email is written down before it leaves** (`app/channels/ledger.py`). Each has a key ("this lead, first email"),
   and a key is used once. After a crash an email that was on its way counts as sent, is never sent again by itself, and
   the founder is told once to look in Sent. The same when the connection drops while the server is taking it. A refused
   email, or one that failed before it was handed over, is tried again. We choose "perhaps not sent, and we say so" over
   "sent twice". It covers campaign emails, follow-ups, call proposals and letters, all through one function,
   `Outreach._leave`.
   **Social posts follow the same rule**, per draft and platform (`Publisher._once`, `Publisher.settle`): Instagram,
   Facebook, YouTube, and LinkedIn and X through Buffer. When nobody can tell whether a post is up, it becomes a job:
   look first, and post by hand only if it isn't there. Before, a dropped answer became a plain "post this by hand" job,
   which could also put it up twice.
2. **One has the floor, the rest go on** (`app/core/floor.py`). Records are still changed by one task at a time. A task
   that waits for an AI, a mail server or Instagram's video processing steps aside, and the next one runs. One person's
   messages keep their order. News for a chat that is being answered goes out after the answer. Telegram is told a
   message is finished only when it is, so a crash in the middle loses none.
3. **Undo is built per action** (`app/pa/undo.py`, `app/wiring_undo.py`). Each action writes down what is needed to put
   it back. A person undoes only their own steps, for 24 hours. Only the step from the message just before is undone at
   once; anything older is named and needs a "yes". What has left stays out, and the reply says so. If something changed
   since, nothing is touched.
4. **A face alone doesn't let things out or hand over power** (`app/identity/assurance.py`, `app/api/confirm.py`). After a
   face sign-in these need a passkey or the password from the last 15 minutes: approving anything, resuming after a
   pause, team and role changes, consent and showing faces, deleting photos, sign-in links, new members, downloads of
   leads or opportunities. The server answers 428 before anything changes; the pages ask and send the same request
   again. Rejecting, pausing, taking back and everyday talk need nothing more. Chat, passkey, password and chat-link
   sessions work as before.

## What it asks of new code

- Anything read before a `router.call` may have changed when it returns. Loop over `list(...)`, and look again before
  acting. Steps that must not be split go under `staying()`.
- A new outgoing email to a lead goes through `Outreach._send` or `send_reply` with a key.
- A new action that a person can take calls `org.undo.did(...)`: with an undoer, or with `how=` when it can't be undone.
- A new action that lets something out or gives access calls `need_strong(...)` before it changes anything.

## Not covered

- The weekly report email to the founder can still arrive twice after a crash.
- Undo does not cover team and permission changes, consent, deleted photos, or a confirmed session report (its number can
  be corrected).
- Two people editing the same draft within the same few seconds: the later one wins, as before.
