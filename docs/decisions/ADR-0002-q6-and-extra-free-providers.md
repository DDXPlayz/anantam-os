# ADR-0002: Confidential data on Groq and Cloudflare (Q6), and extra free providers

Date: 1 Dec 2026. Status: accepted.

## Q6: confidential data

The founder answered **yes** to Question Log Q6 on 1 Dec 2026.

- Confidential data (emails, meeting audio and transcripts, partner details) may go to Groq and Cloudflare Workers AI. Neither trains on API data. Groq keeps none, and Cloudflare keeps none for inference.
- Children's data (`participant`) still never leaves Anantam's own machines. The router enforces this in code, whatever the settings say.
- How it's set: `ALLOW_CONFIDENTIAL_GROQ` and `ALLOW_CONFIDENTIAL_CF` now default to `1`. Setting either to `0` withdraws it with no code change.

## FreeLLMAPI (suggested by the founder)

FreeLLMAPI (github.com/tashfeenahmed/freellmapi, MIT licence) is a self-hosted Node.js proxy. It stacks the free tiers of many providers behind one OpenAI-style endpoint. It claims about 10 billion tokens a month; Better Stack's older write-up says about 4 billion across 28 providers. That figure is the sum of every provider's advertised free quota, and it assumes we hold an account and key at every one of them.

What we found:

- **It doesn't add capacity by itself.** Every token still comes from a provider account we would have to open: in Anantam's name, held by the adult account holder, each with its own sign-up and terms.
- **It can't restrict which provider sees a request.** It picks the upstream itself, so we can't guarantee that confidential data avoids providers that train on free-tier data or sit outside our approved list.
- **Its own description says "Personal experimentation only."** Each provider's terms still apply.
- **Our router already does its job** (fallback, cooldown, quotas) while also enforcing data classes.

Decision:

1. **Use it as a catalogue.** We add the best extra free providers directly to our router, where each one gets its own data-class rules. Added now, public data only until their data terms are read: Cerebras and Mistral.
2. **Keep it as an optional pool.** It's wired in as one route, `freellmapi-pool`, which only ever receives **public** data. It's off unless `FREELLMAPI_URL` and `FREELLMAPI_KEY` are set. If used, it runs on the Oracle server (not exposed to the internet), with keys only for providers whose terms allow organisational use.
3. **Routes without a key are switched off**, so the router never wastes attempts on them.

## Capacity

With Gemini, Groq, Cloudflare and OpenRouter, plus Cerebras and Mistral, there is enough free capacity for routine work: classifying, extracting, summarising, captions and drafts. The founder's Claude subscription (through the Claude lane in their own Claude Code) covers strategy and the posts that matter. Week 1 measurement (Issue 24) replaces these estimates with real numbers.
