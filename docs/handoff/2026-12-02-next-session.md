# Handoff to the next session (written 2 Dec 2026)

**Newer: read `2026-12-05-v1-prototype.md` first.**

**Newer: read `2026-12-02-voice-and-ai.md` for what has been done since.** The AI plan and tasks A to C are built.

Read this first, then `CLAUDE.md`, `docs/spec/vision.md` and ADR-0004 and ADR-0005. Work in small, committed slices.

## Where things stand (the founder calls it v0.2)

- About 10,000 lines of Python and 393 tests passing (`.venv\Scripts\python -m unittest discover -s tests`).
  Ruff is clean.
- Local git, with commits authored "Anantam OS". Nothing is pushed. The founder approved commits (D7).
- Demo: `.venv\Scripts\python -m app.demo` → http://127.0.0.1:8000/demo (launch config "anantam-demo").
- Built:
  - The PA, A.R.T.H.U.R.:
    - wake word plus aliases;
    - Jarvis persona in `app/pa/persona.py`; it calls the founder "sir";
    - open conversation through `brain.converse`.
  - Departments: social, growth engine with mandates, outreach, opportunities, strategist, critic, developer.
  - Graduated autonomy, the self-check watchdog, the daily email batch review (D4), department mailboxes and the
    mailbox view (D13), modular accounts with invite codes (D5).
  - Instagram (trending audio via the Audio API), Facebook and YouTube cross-posting.
  - The red/black HUD dashboard.
- **Nothing is live yet.** No real accounts are connected, and every external API has only been tested with fakes.

## The founder's target experience (the next big piece)

The founder wants to **talk to A.R.T.H.U.R. on the dashboard, by voice and without a keyboard**. Their script:

1. "Arthur, good morning" → he answers out loud with the brief. The brief also arrives on Telegram earlier.
2. "What's my review?" → the waiting approvals appear in a side panel. Going point by point, the founder says
   "approved", "approved", or "get this reworked: …", and each answer maps to the approval desk.
3. "What's the progress on sponsorship? How many leads?" → the full funnel in words. For example: "3,000 sent,
   200 replied, 170 declined, 30 in conversation, 5 promising, ready for a call."
4. "Which one? Give me the details, and let's schedule the call." → company, why they're interested, when
   they're free. Then "I'm free Thursday after 5" → he drafts the reply proposing the slot and sends it after
   the founder's yes. He records the meeting and the calendar invite when the lead confirms, and puts it on the
   to-do list.
5. "Rest everything is handled. Nothing urgent needs you. Enjoy your trip." → an **away mode**:
   - autonomy carries on within mandates and standing approvals;
   - only urgent items escalate;
   - an acting founder takes over if one is set.

### Tasks that follow from it

- **A. A conversation panel on the real dashboard.**
  - Text plus voice. Use the browser's free Web Speech API for listening and speaking. Fall back to Groq
    Whisper when a voice note is recorded.
  - The microphone stays off until activated. Wake on "Arthur".
  - **Security:**
    - the signed-in person is the sender, never a field in the form;
    - CSRF on every POST;
    - every message goes through `AppState.run`, the same dispatcher as Telegram;
    - rate limited.
- **B. A side panel that follows the conversation:** review, mailbox, pipeline and to-dos open beside the chat.
- **C. A voice review loop over `desk.pending()`.**
  - "approved", "rework: note" and "skip" map to `handle_button` and `handle_note`.
  - Read each item back briefly before acting on it.
- **D. Richer reply sorting in outreach.**
  - Sort each reply as declined, interested, question, or wants a call.
  - Add a "promising" flag, so the funnel numbers above exist.
  - `departments/outreach.py` already triages replies; extend it.
- **E. Scheduling from the founder's availability.**
  - "I'm free Thursday after 5" becomes a drafted reply to the lead. The founder approves it, then it sends.
  - When the lead confirms: record the meeting (`meeting:` logic in `wiring_engine.py`) and send the `.ics` invite.
  - Never plan the founder's programme sessions. Calls with leads are fine.
- **F. Away mode.** "I'm away until Sunday" means:
  - escalate only urgent items;
  - send a daily digest;
  - delegate to the acting founder if one is set (`wiring_team.py` has delegation).
- **G. Dashboard design and endpoints.**
  - The founder says both need work. **Ask what specifically, before rebuilding.**
  - The references are in `docs/design/references/` (red and black, Jarvis HUD).
  - Real data only, no fake gauges.

## The AI plan (the founder's biggest worry: "Gemini alone runs out in 2 hours")

**Running 24/7 on the server, all free:**
- A **pool of free providers** through `app/router`: Groq, Gemini, Cerebras, Mistral, OpenRouter's free models
  and Cloudflare. Each has its own daily allowance, and the router spreads calls, measures limits and queues
  when all of them are busy.
- **Self-hosted FreeLLMAPI on the same VPS** as A.R.T.H.U.R.:
  - It pools more free keys behind one endpoint. Its claimed ~10 billion tokens a month is a theoretical sum of
    free tiers, so expect less, but it's still far more than we need.
  - ADR-0002 limits it to public data. Revisit that: when it's self-hosted and its provider list is restricted to
    providers we already accept, it can carry internal data too. Write an ADR.
- **Local Ollama:** the server's small model is the only route allowed to see children's data. The founder also
  approved Ollama on their PC (D2), on drive D only, used while the PC is on.

**Quality work (posts, pitches, strategy, lead research):**
- This runs on Claude through the founder's own subscription, via the Claude lane (`tools/claude_lane_mcp.py`,
  `tools/run_lane.ps1`).
- Explore running the lane **on the server** with headless Claude Code, so it doesn't depend on the PC being
  on. Check that the subscription terms and usage limits allow it before building.

**Not allowed:**
- Paid API routes. Haiku or Opus called through the Claude API are paid, so they are out. Requesty charges per
  use, so it's dropped.
- In development sessions, Opus as advisor and Sonnet or Haiku doing the work is fine. That's Claude Code on the
  founder's subscription, not the running system.

**First steps:**
- Install FreeLLMAPI alongside the app: server setup and a Docker or systemd unit in `infra/`.
- Add each provider's measured daily capacity to the dashboard's "AI models" panel.
- Test the router under a simulated day of load: 100 emails sorted, 20 drafts, the brief, voice notes.

## Keys

- The founder pasted **development** keys in chat (Gemini, FreeLLMAPI, Requesty). Final keys come later.
- Never copy keys into code, docs, memory or commits.
- Only with the founder's go-ahead, put development keys into the local `.env` (git-ignored).

## Working rules (the founder cares about tokens)

- Sonnet by default with an Opus advisor. One task per session. Short replies.
- Read only the lines you need. Run one test file while iterating; run the full suite before committing.
- **Never write a backslash escape (`\n`) through Bash heredocs.** The tool layer turns them into real newlines.
  Use the Edit or Write tools.
- Keep the founder doc current: https://claude.ai/artifact/G3ouMST2K6vcqFZWgd7twS. Section 1c is the
  manual-steps log.

## Waiting on the founder (not blockers for the tasks above)

- After exams: the account sign-ups (founder doc 1b), the CA conversation about registration, which unlocks
  most funding, and the team's decision on a second outreach domain.
