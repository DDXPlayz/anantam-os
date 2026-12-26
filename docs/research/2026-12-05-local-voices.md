# Local voices for A.R.T.H.U.R. (5 Dec 2026)

- Chatterbox (Resemble AI, MIT): expressive, exaggeration control, voice cloning. Served by chatterbox-tts-api
  (github.com/travisvn/chatterbox-tts-api): OpenAI-shaped POST /v1/audio/speech on port 4123, body
  {input, voice?, exaggeration, cfg_weight, temperature}; Docker compose files for GPU/CPU in docker/.
- Kokoro-82M (Apache 2.0): small and fast. Served by Kokoro-FastAPI (github.com/remsky/Kokoro-FastAPI):
  POST /v1/audio/speech on port 8880, body {model: "kokoro", input, voice (e.g. bm_george), response_format}.
  Images ghcr.io/remsky/kokoro-fastapi-gpu and -cpu.
- Both are free and local, so they fit "no paid routes" and may hear any data class; they run on the founder's PC
  (heavy local AI goes there, on D:). The server reaches them over loopback or Tailscale only.
- Not verified on the PC yet: first start downloads the models; check GPU memory with both running.
