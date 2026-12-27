<#
  Sets up Arthur as a tray app on this PC (ADR-0014). Run Install-Arthur.cmd, or:
    powershell -ExecutionPolicy Bypass -File scripts\desktop\setup-arthur-desktop.ps1 [-Server https://address] [-NoLaunch]
  -Server: Arthur already runs on another computer; this PC shows it and listens for it, with the same data (ADR-0030).
  Everything goes inside the repo folder (D:\Projects\anantam-os): the Python packages in .venv, the wake model in
  models\, Electron in desktop\node_modules, and the npm and Electron download caches in .cache\. Nothing on C:
  except the Start menu shortcut and the Windows "start at sign-in" entry the app itself adds.
  Safe to run again: it only fills in what is missing and updates packages.
#>
param([string]$Server = '', [switch]$NoLaunch)
$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path "$PSScriptRoot\..\..").Path
$Desk = Join-Path $Repo 'desktop'
$Cache = Join-Path $Repo '.cache'
function Step($t) { Write-Host "`n== $t" -ForegroundColor Red }
function Ok($t) { Write-Host "   $t" -ForegroundColor Gray }

Step "Arthur desktop setup in $Repo"
New-Item -ItemType Directory -Force -Path $Cache | Out-Null
$env:npm_config_cache = Join-Path $Cache 'npm'
$env:ELECTRON_CACHE = Join-Path $Cache 'electron'
$env:electron_config_cache = $env:ELECTRON_CACHE
$env:PIP_CACHE_DIR = Join-Path $Cache 'pip'

# 1. Python and its packages ------------------------------------------------------------
Step "Python packages"
$Py = Join-Path $Repo '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) {
  $base = Get-Command py -ErrorAction SilentlyContinue
  if (-not $base) { $base = Get-Command python -ErrorAction SilentlyContinue }
  if (-not $base) { throw "Python is not installed. Install Python 3.12 or 3.13 (python.org, tick 'Add to PATH'), then run this again." }
  & $base.Source -m venv (Join-Path $Repo '.venv')
}
& $Py -m pip install --upgrade pip -q
& $Py -m pip install -q -r (Join-Path $Repo 'requirements.txt') -r (Join-Path $Repo 'requirements-desktop.txt')
$voiceReq = Join-Path $Repo 'requirements-voice.txt'     # the voice work's wake engine (openWakeWord), when present
if (Test-Path $voiceReq) {
  & $Py -m pip install -q -r $voiceReq
  if ($LASTEXITCODE -ne 0) { Ok "voice extras did not install; the Vosk check is used instead" }
}
Ok "installed into .venv"

# 2. The fallback wake model (Vosk, offline, ~40 MB) ------------------------------------
Step "Wake model"
$Models = Join-Path $Repo 'models'
New-Item -ItemType Directory -Force -Path $Models | Out-Null
$Model = $null
foreach ($name in @('vosk-model-small-en-in-0.4', 'vosk-model-small-en-us-0.15')) {
  $dir = Join-Path $Models $name
  if (Test-Path $dir) { $Model = $dir; break }
  try {
    $zip = Join-Path $Cache "$name.zip"
    Ok "downloading $name"
    Invoke-WebRequest "https://alphacephei.com/vosk/models/$name.zip" -OutFile $zip -UseBasicParsing
    Expand-Archive $zip -DestinationPath $Models -Force
    Remove-Item $zip
    $Model = $dir; break
  } catch { Ok "could not get $name ($($_.Exception.Message)); trying the next one" }
}
if ($Model) { Ok "using $Model" } else { Ok "no Vosk model: the hotkey still works, and the voice thread's engine is used when it is installed" }

# 3. Node.js and Electron ---------------------------------------------------------------
Step "Electron"
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
  if (Get-Command winget -ErrorAction SilentlyContinue) {
    Ok "installing Node.js LTS with winget (Windows asks for permission)"
    winget install -e --id OpenJS.NodeJS.LTS --accept-source-agreements --accept-package-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
  }
  if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw "Node.js is needed. Install the LTS from nodejs.org, then run this again." }
}
Push-Location $Desk
npm install --no-fund --no-audit --loglevel=error
node node_modules\electron\install.js      # Electron no longer downloads itself during npm install
Pop-Location
$Electron = Join-Path $Desk 'node_modules\electron\dist\electron.exe'
if (-not (Test-Path $Electron)) { throw "Electron did not install. Run this again; if it repeats, delete desktop\node_modules first." }
Ok "Electron ready"

# 4. Settings -------------------------------------------------------------------------------
Step "Settings"
$Cfg = Join-Path $Desk 'arthur-desktop.json'
if (-not (Test-Path $Cfg)) { Copy-Item (Join-Path $Desk 'arthur-desktop.example.json') $Cfg }
$json = Get-Content $Cfg -Raw | ConvertFrom-Json
$json.python = (Join-Path $Repo '.venv\Scripts\python.exe')
if ($Server) {
  $u = $null
  if (-not [Uri]::TryCreate($Server, [UriKind]::Absolute, [ref]$u) -or ($u.Scheme -ne 'https' -and -not $u.IsLoopback)) { throw "-Server needs an address that starts with https://" }
  $json.aosUrl = $u.GetLeftPart([UriPartial]::Authority)
}
if ($Model -and -not $json.wake.vosk_model) { $json.wake.vosk_model = $Model }
[IO.File]::WriteAllText($Cfg, ($json | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding($false)))   # no BOM
Ok "saved $Cfg"

# 5. Microphone permission ------------------------------------------------------------------
Step "Microphone"
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone'
$global = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone' -ErrorAction SilentlyContinue).Value
$desktopApps = (Get-ItemProperty -Path "$key\NonPackaged" -ErrorAction SilentlyContinue).Value
if ($global -eq 'Deny' -or $desktopApps -eq 'Deny') {
  Write-Host "   Windows blocks desktop apps from the microphone. Turn on 'Microphone access' and 'Let desktop apps access your microphone'." -ForegroundColor Yellow
  Start-Process 'ms-settings:privacy-microphone'
}
& $Py -m app.desktop.service --config $Cfg --check
if ($LASTEXITCODE -eq 2) { Write-Host "   No microphone found. Plug one in or allow access, then run this again." -ForegroundColor Yellow }

# 6. Shortcut and launch --------------------------------------------------------------------
Step "Shortcut"
$lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Arthur.lnk'
$sh = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$sh.TargetPath = $Electron
$sh.Arguments = "`"$Desk`""
$sh.WorkingDirectory = $Desk
$sh.IconLocation = "$Electron,0"
$sh.Description = 'A.R.T.H.U.R.'
$sh.Save()
Ok "Start menu: Arthur"

if (-not $NoLaunch) {
  Step "Starting Arthur (look for the red dot in the tray)"
  Start-Process $Electron -ArgumentList "`"$Desk`"" -WorkingDirectory $Desk
}
Write-Host "`nDone. Say 'Arthur' or press Ctrl+Alt+A. Ctrl+Alt+M turns the microphone on and off." -ForegroundColor Green
