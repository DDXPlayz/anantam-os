# Starts A.R.T.H.U.R.'s local voices on this PC (Chatterbox on 4123, Kokoro on 8880). Everything lives on D:.
$ErrorActionPreference = "Stop"
$root = "D:\AI\voices"
New-Item -ItemType Directory -Force -Path $root | Out-Null

# Kokoro-82M (Apache 2.0): one container, GPU image.
docker rm -f kokoro-tts 2>$null | Out-Null
docker run -d --name kokoro-tts --restart unless-stopped --gpus all -p 127.0.0.1:8880:8880 `
  ghcr.io/remsky/kokoro-fastapi-gpu:latest | Out-Null

# Chatterbox (MIT) through chatterbox-tts-api: docker compose from the repo, GPU build.
$cb = Join-Path $root "chatterbox-tts-api"
if (-not (Test-Path $cb)) { git clone https://github.com/travisvn/chatterbox-tts-api $cb }
Push-Location $cb
if (-not (Test-Path ".env")) { Copy-Item ".env.example.docker" ".env" }
docker compose -f docker/docker-compose.uv.gpu.yml up -d
Pop-Location

# A.R.T.H.U.R.'s ears: faster-whisper behind speaches (MIT), OpenAI-shaped, port 8000. Models cached on D:.
$hf = "D:\AI\models\huggingface"
New-Item -ItemType Directory -Force -Path $hf | Out-Null
docker rm -f whisper-stt 2>$null | Out-Null
docker run -d --name whisper-stt --restart unless-stopped --gpus all -p 127.0.0.1:8000:8000 `
  -v "${hf}:/home/ubuntu/.cache/huggingface/hub" ghcr.io/speaches-ai/speaches:latest-cuda | Out-Null
$whisperModel = "Systran/faster-whisper-small.en"
for ($i = 0; $i -lt 30; $i++) {
  try { Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -TimeoutSec 5 | Out-Null; break } catch { Start-Sleep -Seconds 5 }
}
try { Invoke-WebRequest -Uri "http://127.0.0.1:8000/v1/models/$whisperModel" -Method Post -TimeoutSec 600 | Out-Null; Write-Host "Whisper: $whisperModel ready" }
catch { Write-Host "Whisper: could not fetch $whisperModel yet, check 'docker logs whisper-stt'" }

Write-Host "Waiting for the voices to load (the first start downloads the models)..."
foreach ($v in @(@{n="Kokoro"; u="http://127.0.0.1:8880/v1/audio/speech"; b='{"model":"kokoro","input":"Good evening, sir.","voice":"bm_george","response_format":"mp3"}'},
                 @{n="Chatterbox"; u="http://127.0.0.1:4123/v1/audio/speech"; b='{"input":"Good evening, sir."}'})) {
  $ok = $false
  for ($i = 0; $i -lt 60 -and -not $ok; $i++) {
    try { Invoke-WebRequest -Uri $v.u -Method Post -Body $v.b -ContentType "application/json" -OutFile "$root\$($v.n).test" -TimeoutSec 60 | Out-Null; $ok = $true }
    catch { Start-Sleep -Seconds 10 }
  }
  if ($ok) { Write-Host "$($v.n): answering" } else { Write-Host "$($v.n): not answering yet, check 'docker logs'" }
}
Write-Host "Add to .env: CHATTERBOX_URL=http://127.0.0.1:4123, KOKORO_URL=http://127.0.0.1:8880 and WHISPER_URL=http://127.0.0.1:8000, then restart the server."
