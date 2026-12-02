# ADR-0003: Growth departments, children's media, and self-expansion

Date: 2 Dec 2026. Status: accepted (built in the overnight pass; founder direction from 1-2 Dec 2026).

## People finish what only people should do

The AOS finds and prepares; a person does the final step wherever a platform, the law or trust requires it.
Examples:
- the final conversation with a warm lead;
- sign-ups and submissions on portals;
- opening new accounts;
- adding Instagram's trending audio to a reel.

These come as guided hand-offs: steps, copy-ready text, link, deadline, and Done / I'll do it / Can't.
The guidance makes the human step fast without automating what platforms forbid (automated sign-ups,
connection requests, scraping behind logins).

## Claude writes what carries the brand

Posts, campaign emails, application packs, strategy and critiques are written by the founder's Claude (the
Claude lane). Free models do bulk work: triage, extraction, personalisation inside approved templates, and
transcription. Every number in any draft must match a verified fact, or the draft is rejected and a safe
fallback is used. If the lane hasn't run within 18 hours, free models draft so the day's post isn't lost.

## Children's photos

- Processed only on Anantam's machines (OpenCV): faces are detected and blurred.
- Only face-safe copies are posted, unless the founder confirms a class consent: every student has a signed
  guardian form covering that platform.
- Consent is a read-back, protected, append-only fact. Withdrawing it blurs faces again for anything new, and
  the gate re-checks consent at approval time.
- Unblurred originals with faces are deleted after 90 days unless consented.
- `delete photos:` removes a session's files, withdraws drafts, and creates a takedown job for anything
  already posted.

## Self-expansion only through approval

The strategist can propose a new pipeline. The founder approves it (Tier 3). The founder's Claude Code then
builds it on a branch with tests. A person reviews and deploys it. The system never writes or deploys code on
its own.

## Pausing never loses work

The pause switches stop sending, not thinking. Drafts and approvals keep collecting while paused; approved
posts are held and go out on `resume`.
