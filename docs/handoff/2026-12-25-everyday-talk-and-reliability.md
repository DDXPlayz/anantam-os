# Handoff: critique, everyday talk and reliability (25 Dec 2026)

Branch `claude/project-thread-7h2u6r`, on top of PR 15. Merge order: 12, 13, 14, 15, then this one. Decision: ADR-0021.
Tests: `tests/test_reliability.py`, `tests/test_everyday.py`.

## Still weak or not working

- Never tried for real: microphone, the Windows app after these changes, Claude, free AI, email, Telegram, WhatsApp, posting.
- Without AI, posts are template text, notes are not summarised, and "make it shorter" waits for a model.
- "Write a caption" and "make a reel from yesterday's session" are only noted on a list (Social Studio's branch).
- Page scanning is not built. Goals choose their steps since ADR-0025. Hinglish covers common phrases only.
- Face sign-in is a convenience: a video or mask can pass it.
- No undo. No calls or messages to people outside the team. No live lookups.
- An email can go out twice if the computer dies between sending and saving.
- One worker handles messages in order; a slow AI answer holds others up for up to 40 seconds.
