# ADR-0027: Erasing a participant when a guardian withdraws

Date: 2026-12-26. Status: proposed (built; the founder reviews in the pull request). Amends the append-only rule in
`app/core/journal.py` (Final Architecture, the fact ledger).

## Context

Facts, events and audit are append-only, enforced by database triggers that refuse every UPDATE and DELETE. That is
what makes the ledger trustworthy, but it also meant a child's data could never be removed: a parent withdrawing
consent, or asking for their child's data to be deleted, could not be honoured. Photos had a per-session delete; facts,
logs, face templates, drafts and queued AI jobs had none.

## Decision

1. **A recorded erasure is the only exception.** Two new append-only tables: `erasures` (id, who asked, when, why with
   the name taken out, and how much was erased: never the erased content) and `erased_rows` (which ledger row each
   erasure covers). The UPDATE trigger on facts, audit and events now allows exactly one change: overwriting a row
   named in `erased_rows` with that erasure's tombstone, `{"erased": "<erasure id>"}`, keeping its sequence number and
   id. Anything else is still refused, DELETE is still refused, and a tombstone can't be changed again. Rows keep their
   place, so chains of corrections (`supersedes`) never point at nothing.
2. **Existing databases** get the new trigger when the journal opens (the old one is replaced in one transaction).
   Loading skips tombstones.
3. **`erase participant: <full name> | <why>`** in chat, founder only. Arthur reads back how much it found (facts, log
   entries, tagged photos, drafts and jobs) and asks for `erase <code>`, a one-time code; anything else cancels. After
   a face sign-in both steps need a passkey or a recent password (`need_strong`, ADR-0023). A name that is also a team
   member's is refused, because their own records couldn't be told apart.
4. **What it erases** (`app/wiring_erasure.py`), matching the name as whole words in any case:
   - facts, events and audit rows that name them, in memory and in the database (tombstoned);
   - the studio's photos tagged with them: every copy, the boards and unposted approval cards made from them
     (`StudioDesk.erase`), their face templates and name (`People.forget`), the event's photos.csv, and the
     photo-level consent records of those photos (consents are rebuilt afterwards);
   - the name, replaced by `[erased]`, in approval drafts, Claude-lane job payloads, hand-offs, notices, queued
     messages, conversation state, Arthur's recent chat turns and studio drafts, then in any saved record that still
     has it;
   - afterwards it looks again and reports any place still holding the name, so nothing is claimed that wasn't done.
5. **What stays**: the erasure record and one audit entry (`participant.erased`) and event, none holding the name.
   Published posts can't be unpublished from here: their count is reported so a person takes them down.

## Consequences

- The ledger is no longer strictly append-only; it is append-only except for recorded erasures, and the database
  enforces that.
- Session photos sent in chat aren't linked to individual children, so they are not found by name: "delete photos:
  <session>" still removes a whole session's photos. Name-tagging in the studio is what lets a single child's photos
  be found.
- Copies of the database made before an erasure (`Journal.backup_to`, or any server backup) still hold the data; the
  app schedules no backups itself, so whoever keeps backups must expire or re-erase them.
