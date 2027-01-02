# A.R.T.H.U.R.'s local voices (on the founder's PC)

Two free, open voices. Both run on the PC's GPU and keep everything on D:. The server calls them through the
router (`speak` capability, routes `chatterbox-local` and `kokoro-local`), so the router rules still hold:
no paid route, private addresses only.

| Voice | Licence | Port | What it's for |
|---|---|---|---|
| Chatterbox (Resemble AI) via [chatterbox-tts-api](https://github.com/travisvn/chatterbox-tts-api) | MIT | 4123 | The expressive voice (exaggeration slider in Voice Lab) |
| Kokoro-82M via [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) | Apache 2.0 | 8880 | Fast backup voice |

## Set up (once)

Needs Docker Desktop with the NVIDIA GPU option on. In PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File D:\Projects\anantam-os\scripts\voice\start-voices.ps1
```

It clones chatterbox-tts-api into `D:\AI\voices`, starts both containers and checks that each one answers.

On a Mac that runs Arthur: `bash scripts/voice/start-voices-mac.sh` starts Kokoro and Whisper on the processor. It is
optional; without it Arthur uses the Mac's own voice. Not tried on a Mac yet (it needs Docker Desktop).

## Tell the server where they are

In the server's `.env` (the PC's `D:\Projects\anantam-os\.env` when the server runs on the PC):

```
CHATTERBOX_URL=http://127.0.0.1:4123
KOKORO_URL=http://127.0.0.1:8880
```

When the server runs elsewhere, use the PC's Tailscale address (100.x.y.z or name.ts.net). Public addresses are
refused. Optional: `KOKORO_VOICE=bm_george`, `CHATTERBOX_VOICE=<a voice you uploaded>`.

Restart the server. In the command center, Voice Lab lists the voices that answered; pick one and press Audition.
When neither runs, Arthur uses the browser's own voice and says so once.

## Arthur's ears: local Whisper (speech to text)

`start-voices.ps1` also starts [speaches](https://github.com/speaches-ai/speaches) (faster-whisper, MIT) on port
8001 (8000 is the Arthur server), with models cached in `D:\AI\models\huggingface`. Add `WHISPER_URL=http://127.0.0.1:8001` to `.env`.
The router then prefers it for every transcription (route `whisper-local`), and the wake check gets Whisper's own
confidence. When it is off, Groq Whisper still transcribes but gives no score, so Arthur asks "Did you call me?"
before acting on an unsure wake. Optional: `WHISPER_MODEL=Systran/faster-whisper-medium.en` for more accuracy.

## The wake word: "Arthur" with a confidence check (ADR-0013)

```powershell
cd D:\Projects\anantam-os
pip install -r requirements-voice.txt          # openWakeWord, onnxruntime, sounddevice (PC only)
python -m app.voice.wake_engine doctor         # what runs here, what falls back
python -m app.voice.wake_engine listen         # say "Arthur, ..." and watch the scores and decisions
```

Without a wake model, `listen` uses local Whisper alone (engine `stt`): it works, it just transcribes every
utterance. For the two-stage check, train an "Arthur" model once with openWakeWord's training notebook
(https://github.com/dscripka/openWakeWord, "Training New Models"; use the phrase "arthur" and "hey arthur"), and
save it as `D:\AI\models\wakeword\arthur.onnx` (or set `WAKE_MODEL_PATH`). Do not use openWakeWord's pretrained
models: they are licensed for non-commercial use only. Run once in Python:
`import openwakeword.utils; openwakeword.utils.download_models()` to fetch the shared feature models.

Tuning: `listen --sensitivity low|normal|high`, or set it in the command center prefs (`wakeSensitivity`,
`wakeActAt`, `wakeConfirmAt`). Scores go to `data/voice/wake-log.jsonl` (the CLI) or next to the database (the
server); `GET /api/v1/live/wake/tuning` reads them and suggests a sensitivity.
