# Handoff, 2026-12-25: send once, turns, undo, face limits

Decision record: ADR-0023. PR 21 now holds PRs 12 to 21, so it is the only one to merge.

| Weak point | Now | Where | Tests |
|---|---|---|---|
| An email could go out twice after a crash | Written down before it leaves; never repeated | `app/channels/ledger.py`, `Outreach._leave`, `Outreach.settle` | `tests/test_send_once.py` |
| A social post could go up twice after a crash or a dropped answer | Written down per platform before it goes; if unsure, a person looks first | `Publisher._once`, `Publisher.settle` | `tests/test_post_once.py` |
| One slow AI answer held everyone up | Others go on while one waits | `app/core/floor.py`, `AppState.take`, `WorkBoard`, `TelegramPoller` | `tests/test_floor.py`, `tests/test_concurrency.py` |
| No undo | `undo`, `undo the reminder`, `what can you undo` | `app/pa/undo.py`, `app/wiring_undo.py` | `tests/test_undo.py` |
| A video or mask could approve things | Passkey or password first | `app/identity/assurance.py`, `app/api/confirm.py` | `tests/test_face_step_up.py` |

Undo covers: reminders and to-dos; approving and rejecting posts, campaigns, letters, email batches and applications
(until they leave); a corrected head count; sessions noted, moved or cancelled; decisions, commitments and "remember";
jobs passed on; work and goals started or stopped; pause, resume and away mode; a post's planned time; leads and ideas; steps
added to a goal; saved pages.

Checked: the whole test suite, and approving after a face session in a real browser (command center and phone page).
Not checked: real posting to Instagram, Facebook, YouTube or Buffer, a real mail server dropping mid-send, real slow AI providers, a real Telegram bot, a real camera.
