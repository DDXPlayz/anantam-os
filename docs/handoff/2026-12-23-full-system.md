# Handoff: the full-system pass (23 Dec 2026)

Branch `claude/project-thread-hixblr`, on top of PR 14. Merge order: 12, 13, 14, then this one. Decision: ADR-0019.

## State of each department

"Works" means the whole path ran in tests, with a scripted AI in place of Claude. No department has yet done real work
with a real account.

| Department | Asked in plain words | Ends with | Missing for full operation |
| --- | --- | --- | --- |
| Strategist | works | a plan, or a goal the others carry out | Claude signed in on the PC |
| Social Media | works | one draft and one approval card | a social account; until then posts are posted by hand |
| PR and publicity | works | press ideas and a note, or a story to approve | a blog or press account; published by hand |
| Partnerships | works | organisations found, or a standing approval | Claude (web research), an email account |
| Sponsorship and funding | works | a standing approval, then the pitch | Claude, an email account |
| Opportunities | works | grants with official pages; the best go to approval | Claude (web research) |
| Outreach | works | an email to approve, then sent or handed to a person | an email account |
| Developer | works up to approval | a card; the build needs a development session | by design, never on the server |
| Analyst | works | counts from the records | Instagram, for reach and followers |
| Critic and advisor | works | honest notes to the founder | Claude signed in |

Mailbox, inbox sorting, planner, publisher, scout, media, trends, reports and platforms worked before this pass and were
left alone, apart from saving what a restart lost. Meeting notes are now kept, and their items can be started with one tap.

## Not built

- Page scanning (reading documents from photos or a scanner). There is no such module in the repository.
- Nothing new was added to Instagram posting. A post still needs an approval, or a standing approval the founder gave
  (ADR-0005), and no account is connected.

## Not checked, because it needs the founder's PC or accounts

- A real microphone and speaker, the wake word in a real room, Chatterbox, and Whisper on the PC's own GPU.
- Claude doing the departments' work, and the free AI services since this change.
- Sending an email, posting anywhere, Telegram and WhatsApp.
- Windows. Everything here ran on Linux.

## Try it on the PC

1. `python -m tools.voice_check` with the voice servers on: it speaks, listens to itself and compares.
2. Say or type "find grants we can apply for", then "work".
3. Say "increase our visibility over the next month", then "G1".

## Next

1. One real week on the PC: Claude signed in, one email account, one social account.
2. Hindi and Hinglish wording in `app/pa/intents.py`, from what is really said.
3. Page scanning, if the founder wants it: decide what it is for first.
