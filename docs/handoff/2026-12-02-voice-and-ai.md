# Handoff: AI plan and dashboard voice (2 Dec 2026, later session)

Follows `2026-12-02-next-session.md`. Read that for the founder's target script and the working rules.

## Done

- **AI plan.** ADR-0006, `infra/freellmapi/` and `infra/setup-freellmapi.sh` (never run on a real server; Docker
  is not installed on the PC). The router counts tokens, keeps a quarter of Groq's daily tokens for conversation,
  and falls back to Cloudflare's small model for talking and drafts. Published limits:
  `docs/research/2026-12-02-free-tier-limits.md`. Simulated day: `python -m tests.test_capacity` (normal load
  loses nothing; conversation holds at 5x; at 10x it runs out). The fakes don't model local model speed.
- Cerebras and Mistral have no lasting free API tier. Their routes remain, off without a key.
- Nothing ever replayed the router's "queue"; the wording now says those jobs used a fallback.
- **Handoff tasks A, B, C.** Dashboard talk panel, side panel (review, pipeline, mailbox, to-dos), voice review
  loop (ADR-0007). Checked in the demo by typing; **microphone and speech output untested**.

## Still to do

- D (reply sorting and the funnel in words), E (scheduling from availability), F (away mode).
- G: ask the founder what specifically is wrong with the design and endpoints.
- The page's lists below the talk panel update only on reload.
- On the server: run the pool setup, then replace published limits with measured ones.
- Check whether the Claude lane may run headless on the server under the subscription terms (not researched yet).

## Waiting on the founder

- Allow internal data in the pool? (`ALLOW_INTERNAL_POOL`, default off.) Recommendation: leave off until the
  pool's providers' data terms are read.
- Keep hands-free, knowing Chrome sends its audio to Google?

## Real keys (2 Dec, local `.env`)

- Groq chat and transcription and Cloudflare answered. Gemini returned 503 twice after the model-name fix. The
  pool answered once (`X-Routed-Via: ovh/Qwen3.5-9B`, terms unread), then timed out and returned 502.
- `python -m app.demo --ai` runs the demo on real free models with sample data; conversation worked on Groq.
- Task D must put lead counts into the status the PA reads: asked about sponsorship, it said it had none.
