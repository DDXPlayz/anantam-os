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
