# Free AI tier limits, as published (fetched 2 Dec 2026)

These are **published** numbers, to be replaced by measured ones once real keys are on the server.

| Provider | Free limits found | What it means for us | Source |
| --- | --- | --- | --- |
| Groq `openai/gpt-oss-120b` | 30 req/min, 1,000 req/day, 8,000 tokens/min, 200,000 tokens/day | Tokens bind long before requests. The page text may show the Developer plan's base table: confirm in the Groq console. | https://console.groq.com/docs/rate-limits |
| Groq `whisper-large-v3-turbo` | 20 req/min, 2,000 req/day, 7,200 audio s/hour, 28,800 audio s/day | Plenty for voice notes. | same |
| Cloudflare Workers AI | 10,000 neurons/day, resets 00:00 UTC. Llama 3.1 8B fp8-fast: 4,119 neurons per M input tokens, 34,868 per M output. Whisper turbo: 46.63 neurons per audio minute. | About 1,300 email sorts (1,000 in, 100 out) or about 214 audio minutes a day, shared. | https://developers.cloudflare.com/workers-ai/platform/pricing/ |
| Gemini | Flash free limits are **not published**; they show only inside AI Studio. | Count it as unknown. It only ever gets public data here. | https://aistudio.google.com/docs/rate-limits |
| OpenRouter `:free` models | 20 req/min; 50 req/day (1,000 after buying credits, which we will not do) | Small public-only extra. | https://openrouter.ai/docs/api-reference/limits |
| Cerebras | **No permanent free tier**: a $5 trial that expires after 30 days. | Do not count on it. | https://inference-docs.cerebras.ai/support/rate-limits |
| Mistral | Free mode includes **no API usage** (HTTP 402 until pay-as-you-go). | Do not count on it; we will not enable pay-as-you-go. | https://docs.mistral.ai/deployment/laplateforme/tier/ |

Training use of free-tier data was not stated on any of these pages. ADR-0002 records the earlier reading for Groq and
Cloudflare.

## Measured (2 Dec 2026, the founder's development keys, response headers)

- Groq `openai/gpt-oss-120b`: 1,000 requests a day and 8,000 tokens a minute, matching the published figures.
- Groq `whisper-large-v3-turbo`: 2,000 requests a day, matching.
- Gemini: `gemini-2.5-flash` is closed to new accounts; the route now uses the `gemini-flash-latest` alias.
- Cloudflare Llama 3.1 8B answered. Cloudflare Whisper is not wired (different API).

## Conclusion

Anantam's daily work is mostly internal or confidential data. Only Groq, Cloudflare and Anantam's own machines may
see that (ADR-0002). So the limit that matters is **Groq's 200,000 tokens a day plus Cloudflare's 10,000 neurons**,
not Gemini. `tests/test_capacity.py` runs a simulated day against these numbers.
