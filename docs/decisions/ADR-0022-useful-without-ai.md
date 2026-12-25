# ADR-0022: Useful without AI

Date: 25 Dec 2026. Status: accepted, until Dhruva says otherwise.

## Why

With no model connected or free, posts were one sentence with a new number, a change waited for hours, meeting notes were
a flat list, pitches never appeared, and only short Hinglish was understood.

## Decision

- `app/plain/` holds what is written and sorted by rules. It never calls a model.
- **Posts** (`posts.py`, `topics.py`): an opening, a thought and a closing line, each the one used longest ago in the last
  12 posts. The founder's report is only used to find the subject. It is never quoted, because it can hold a child's name,
  a school or an unconfirmed number. A part that says something did not happen is ignored.
- **Changes** (`edits.py`): exact changes ("no hashtags", "change X to Y") are always made by rules, at once. Style
  changes ("shorter", "more formal", "rewrite it") go to an AI when there is one. What no rule can do is said, and the
  draft always comes back to the approval desk instead of being lost. The confirmed-number check is unchanged.
- **Meeting notes** (`minutes.py`): decided, to do (and who), open, also said. Only words that say so make a decision, and
  a person still confirms each one. Remarks left out of a long transcript are counted in the answer.
- **Emails** (`pitch.py`, `app/wiring_plain.py`): CLAUDE.md says pitches are Claude's. That stays true whenever a Claude
  is set up, even while it rests. Only when the lane worker runs with no Claude to call is a plain draft put on the
  approval desk, marked "plain rules, no AI". A person approves it like any other campaign. Letters leave what only a
  person knows in [brackets], and those are never sent automatically.
- **Hinglish** (`app/pa/hinglish.py`): a request is turned into the English one the rules already know, so rights,
  approval and tracking are the same code. Reports, "shayad", "karte hain" and "mat karo" are never turned into a request.
  This replaces the short list of Hindi rules in `intents.py`.

## Limits

- Rules can't be witty, change the angle of a post, or summarise in new words.
- Hindi in Devanagari is not understood by these rules.
- With the worker switched off (`CLAUDE_LANE_WORKER=off`), pitches still wait for a Claude Code session.
