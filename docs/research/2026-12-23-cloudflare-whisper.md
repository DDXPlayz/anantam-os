# Cloudflare Whisper (23 Dec 2026)

- Model `@cf/openai/whisper-large-v3-turbo`: https://developers.cloudflare.com/workers-ai/models/whisper-large-v3-turbo/
- Input: `audio` (we send base64), optional `task`, `language`, `vad_filter`, `initial_prompt`. Output: `text`, `segments`, `vtt`.
- Listed price $0.000513 per audio minute. The page does not say whether the daily free allowance covers it, so the route
  is held to 150 recordings a day. Check the account is on the free plan, where going over fails instead of charging.
- The request is built from this page and tested with a stand-in. It has not been tried with a real key.
