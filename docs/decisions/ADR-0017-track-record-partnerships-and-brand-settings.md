# ADR-0017: Track record, Partnerships, and brand words as settings

Date: 2026-12-23. Status: accepted (built; the founder reviews in the pull request).

## Context

Anantam is moving away from its earlier competition-based programme. The vision and brand will be new, but the past work is
real and useful in pitches, applications and publicity. The old wording was written into the prompts, the history sat in a
file no department read, and Partnerships existed only as a kind of lead inside outreach. Voice notes could be sent to a
cloud provider although they may mention children.

## Decision

1. **Brand words are settings.** `ORG_NAME`, `ORG_ABOUT`, `ORG_SHORT`, `ORG_HASHTAGS` and `INSTAGRAM_HANDLE` in
   `app/config.py` feed every prompt. The defaults are neutral placeholders, not a proposed brand. There is no default
   handle.
2. **The track record is a private file.** `TRACK_RECORD_PATH` points at it. This repository is public, so the file is
   never committed and the tests use invented history.
3. **Nothing from it is used until the founder confirms it.** `track record` shows the whole list, `drop from track
   record: 3b` removes an item, and `confirm track record` works only after the list was shown. A changed file asks again.
4. **Flagged claims never enter the ledger.** Items marked `hold`, disputed or confidential are left out at loading;
   the founder sees only how many. Items marked `record` answer the team's questions and stay out of public text.
5. **Past numbers stay with their activity.** They are stored as `past_*` kinds, so they never add to session totals, and a
   text that uses one must be about the activity it belongs to. The claims go to the gate, so dropping a fact
   blocks a waiting draft that relies on it. Session captions and the weekly planner don't receive the history.
6. **Partnerships is a department** (`app/departments/partnerships.py`): its own pitch (working together, not a
   request for money), a brief for the founder when a partner lead agrees to talk, a register of partners, and a
   check-in job after 30 quiet days, at most two a day. It names what is for the founder to decide and never plans sessions.
7. **Local-only listening.** `VOICE_NOTES_LOCAL=1` sends recordings to local Whisper or nowhere. It uses the ability only
   local Whisper offers, and stops if any other route ever offers it. The router's list of providers allowed children's
   data (`LOCAL_PROVIDERS`) is unchanged. It is off by default, because it needs Whisper running on the PC.
8. **A Whisper address on Arthur's own port is switched off** and reported by `tools.local_check`.

## Consequences

- With no file and no settings, Arthur works as before with neutral wording.
- The founder has to read one list before past work appears in public text.
- With local-only listening and the PC off, Arthur asks people to type.
- Reply content and email subjects are not passed into partner briefs, so a brief can miss what was already said.
