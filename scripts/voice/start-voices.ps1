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
Write-Host "Add to .env: CHATTERBOX_URL=http://127.0.0.1:4123 and KOKORO_URL=http://127.0.0.1:8880, then restart the server."
