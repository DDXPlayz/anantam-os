#!/bin/bash
# Starts Arthur's local voice (Kokoro, 8880) and ears (Whisper, 8001) on a Mac that runs Arthur (ADR-0030). Optional:
# without them Arthur speaks with the Mac's own voice. Needs Docker Desktop. The processor versions are used, because
# Docker on a Mac can't reach its graphics chip; Chatterbox is left out, it is too slow that way.
#   bash scripts/voice/start-voices-mac.sh
set -euo pipefail
docker info >/dev/null 2>&1 || { echo "Open Docker Desktop first (https://www.docker.com/products/docker-desktop), then run this again."; exit 1; }
MODEL="Systran/faster-whisper-small.en"

begin() {   # name, then the docker run arguments: started if it exists, made if not
  local name=$1; shift
  if docker container inspect "$name" >/dev/null 2>&1; then docker start "$name" >/dev/null
  else docker run -d --name "$name" --restart unless-stopped "$@" >/dev/null; fi
}
begin kokoro-tts -p 127.0.0.1:8880:8880 ghcr.io/remsky/kokoro-fastapi-cpu:latest
begin whisper-stt -p 127.0.0.1:8001:8000 -v arthur-whisper:/home/ubuntu/.cache/huggingface/hub ghcr.io/speaches-ai/speaches:latest-cpu

answers() { for _ in $(seq 1 60); do curl -fsS -o /dev/null --max-time 5 "$1" 2>/dev/null && return 0; sleep 5; done; return 1; }
if answers http://127.0.0.1:8001/health && curl -fsS -o /dev/null --max-time 900 -X POST "http://127.0.0.1:8001/v1/models/$MODEL"
then echo "Whisper: ready"; else echo "Whisper: not ready yet, see: docker logs whisper-stt"; fi
if answers http://127.0.0.1:8880/health; then echo "Kokoro: ready"; else echo "Kokoro: not ready yet, see: docker logs kokoro-tts"; fi
echo "Add to .env: KOKORO_URL=http://127.0.0.1:8880 and WHISPER_URL=http://127.0.0.1:8001, then restart Arthur."
