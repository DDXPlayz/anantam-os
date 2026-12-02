# ADR-0006: A self-hosted FreeLLMAPI pool, and what it may see

Date: 2 Dec 2026. Status: accepted for public data; **internal data waits for the founder's yes**.
Revisits ADR-0002.

## Decision

- FreeLLMAPI runs on the same server as A.R.T.H.U.R., from a pinned image (`v0.16.57`), bound to `127.0.0.1`,
  with its update check off (`infra/freellmapi/`). Docker, not a hand-built Node service: the project publishes
  an ARM64 image, and building it ourselves would add a Node toolchain and a native module to maintain.
- The router refuses a pool address that isn't private.
- By default the pool gets **public** data only. It may also get **internal** data only if all of these hold:
  1. `ALLOW_INTERNAL_POOL=1` (the founder's switch, off by default);
  2. `FREELLMAPI_PROVIDERS` names the providers whose keys are in the pool;
  3. every one of those providers has had its data terms read and recorded in `docs/research/`.
- The router enforces part of condition 3: if the list names a provider that only gets public data directly
  (Gemini, OpenRouter, Cerebras, Mistral), internal data stays out of the pool. The platform names the pool
  reports have not been seen on a real server: after the first call, copy them exactly into the list.
- Confidential and children's data never go to the pool.
- If an answer comes back from a provider outside the list (`X-Routed-Via` header), it is thrown away, the pool
  rests for a day and the founder is told. This only detects a mistake: the text has already been sent. The real
  guarantee is **which keys we put in the pool**.
- Put keys in the pool only for providers the router does not already call directly (not Groq, Cloudflare,
  Gemini or OpenRouter). Otherwise one allowance is counted twice and loses its per-provider data rules.

## Honest limits

- The pool adds capacity only through provider accounts we open and keys we add.
- Its README says it is "for personal experimentation and learning, not production". Nothing essential may
  depend on it: it is always a fallback.
- It fetches a signed model catalogue from freellmapi.co twice a day. Its README says that server never sees
  prompts, completions or keys. We have not audited the code.

## Capacity (see docs/research/2026-12-02-free-tier-limits.md)

Gemini only ever gets public data, so "Gemini runs out" does not stop the daily work. What matters is Groq
(200,000 tokens a day) and Cloudflare (10,000 neurons a day). To protect talking:

- the router now counts tokens and keeps a quarter of Groq's daily tokens for live conversation;
- Cloudflare's small model is now the backstop for conversation and drafts when Groq is resting.

Cerebras and Mistral no longer offer a lasting free API tier, so they are not counted.
