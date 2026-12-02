# AI agents and which model runs what

Date: 1 Dec 2026. No paid model is ever called: the router refuses paid routes, and no adapter for one exists.

## The agents

| Agent | What it does | Data class | First choice | Fallbacks |
| --- | --- | --- | --- | --- |
| PA (chat) | Understands your messages, records reports, reads back decisions, sends approval cards | internal | Rules first (instant); Groq gpt-oss-120b | Cloudflare Llama 8B, local small model |
| Voice notes | Transcribes WhatsApp/Telegram voice notes (Hindi, English) | confidential | Groq Whisper | Cloudflare Whisper, local Whisper |
| Intake | Pulls counts, dates and gaps out of reports | internal | Groq | Cloudflare, local |
| Children's data | Faces, names, consent matching, blurring | participant | Local only (Oracle CPU) | Your PC worker; else waits |
| Social / PR | Captions, carousels, reel scripts from verified activities | internal | Groq; Claude lane for important posts | Cerebras/Mistral on public-only text, template |
| Brand critic | Checks drafts against the brand voice before you see them | internal | A different model family from the drafter | Claude lane |
| Research | Funders, CSR programmes, grants, competitions, comparable NGOs | public | Gemini Flash | OpenRouter free, Cerebras, FreeLLMAPI pool |
| Outreach | Personalised emails from approved templates | internal | Groq | Cloudflare, template merge |
| Meetings | Transcripts, summaries, action items, decisions to confirm | confidential | Groq Whisper + Groq | Cloudflare |
| Growth strategist | Weekly campaign proposals for one-tap approval | internal | Claude lane (Opus), overnight | Groq gpt-oss-120b |
| Reports | Daily brief, weekly email, dashboard | internal | Template (no AI needed) | Groq for the summary paragraph |

## Performance

- **Chat replies:** rules answer instantly. Groq usually answers in under 2 seconds, so the PA feels live.
- **Quality:** free models are good at classifying, extracting, summarising and routine drafts. Strategy and the posts that matter go to Claude through the Claude lane. When the lane is off, they wait for it or go to the best free model, and the reply says which.
- **Limits:** free tiers have daily caps. Work is queued by priority (interactive, then deadline, then batch, then overnight), so chat never waits behind batch work.
- **Always works:** if every AI route is down, the PA still records reports, sends reminders and builds the brief from templates. Nothing is lost; AI jobs wait in the queue.
- **Risk:** providers change free tiers. The router measures real limits in week 1, and a new provider is added with one entry and a key.
