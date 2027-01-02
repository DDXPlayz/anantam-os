#!/bin/bash
# Sets up Arthur as a menu bar app on this Mac (ADR-0030). Double-click Install-Arthur.command, or:
#   bash scripts/desktop/setup-arthur-mac.sh [--server https://my-pc.tail1234.ts.net | --here] [--no-launch]
#   --server ADDRESS   Arthur already runs on another computer: this Mac shows it and listens for it (same data)
#   --here             this Mac runs Arthur itself
# With neither, it asks once. Everything goes inside the repo folder (.venv, models/, .tools/, desktop/node_modules,
# .cache/) except the app itself (~/Applications/Arthur.app) and its settings in ~/Library. No admin password needed.
# Written for the bash 3.2 that comes with macOS. Safe to run again: it fills in what is missing and updates packages.
# Nothing of yours is deleted: a folder that has to make way is moved to .cache/old.
set -euo pipefail

SERVER=""; HERE=0; LAUNCH=1; FIRST=0
while [ $# -gt 0 ]; do
  case "$1" in
    --server) SERVER="${2:-}"; [ -n "$SERVER" ] || { echo "--server needs an address"; exit 1; }; shift 2 ;;
    --here) HERE=1; shift ;;
    --no-launch) LAUNCH=0; shift ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

REPO=$(cd "$(dirname "$0")/../.." && pwd)
DESK="$REPO/desktop"
CACHE="$REPO/.cache"
CFG="$DESK/arthur-desktop.json"
APP="$HOME/Applications/Arthur.app"
step() { printf '\n\033[31m== %s\033[0m\n' "$1"; }
ok() { printf '   %s\n' "$1"; }
stop() { printf '\n%s\n' "$1" >&2; exit 1; }

[ "$(uname -s)" = Darwin ] || stop "This script is for a Mac. On Windows, double-click Install-Arthur.cmd."
step "Arthur setup in $REPO"
mkdir -p "$CACHE/old" "$REPO/.tools" "$HOME/Applications"
WORK=$(mktemp -d "$CACHE/setup-XXXXXX")                             # unpacking happens here
trap 'rm -rf -- "${WORK:?}"' EXIT
aside() { if [ -e "$1" ]; then mv "$1" "$(mktemp -d "$CACHE/old/$(date +%Y%m%d)-XXXXXX")/"; fi; }
export npm_config_cache="$CACHE/npm" electron_config_cache="$CACHE/electron" PIP_CACHE_DIR="$CACHE/pip"

# 1. Python ---------------------------------------------------------------------------------
step "Python"
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
good_python() { "$1" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 13))' >/dev/null 2>&1; }
find_python() {
  local c p
  for c in python3.12 python3.13 python3.11; do
    p=$(command -v "$c" || true)
    if [ -n "$p" ] && good_python "$p"; then BASE="$p"; return 0; fi
  done
  return 1
}
PY="$REPO/.venv/bin/python"
if ! good_python "$PY"; then
  BASE=""
  if ! find_python && command -v brew >/dev/null 2>&1; then
    ok "installing Python 3.12 with Homebrew"
    brew install python@3.12 && find_python || true
  fi
  if [ -z "$BASE" ]; then
    open "https://www.python.org/downloads/macos/" || true
    stop "Python 3.12 is needed (the one that comes with macOS is too old). Install it from the page that just opened, then run this again."
  fi
  aside "$REPO/.venv"                                 # made by another computer or an old Python
  "$BASE" -m venv "$REPO/.venv"
fi
ok "$("$PY" --version)"

# 2. Where Arthur runs ----------------------------------------------------------------------
if [ ! -f "$CFG" ]; then cp "$DESK/arthur-desktop.example.json" "$CFG"; FIRST=1; fi
NOW=$("$PY" -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8-sig")).get("aosUrl", ""))' "$CFG")
LOCAL="http://127.0.0.1:8000"
if [ "$HERE" = 1 ]; then SERVER="$LOCAL"
elif [ -z "$SERVER" ] && [ "$FIRST" = 1 ] && [ -t 0 ]; then
  step "Is Arthur already running on another computer?"
  ok "If so, paste its address, so this Mac shows the same Arthur with the same data."
  ok "(On that computer: python -m tools.share_home, or the menu's \"Copy the address for my other devices\".)"
  read -r -p "   Address, or just Return to run Arthur on this Mac: " SERVER
fi
[ -n "$SERVER" ] || SERVER="${NOW:-$LOCAL}"
case "$SERVER" in http://127.0.0.1*|http://localhost*) RUNS_HERE=1 ;; *) RUNS_HERE=0 ;; esac

# 3. Python packages ------------------------------------------------------------------------
step "Python packages"
"$PY" -m pip install --upgrade pip -q
if [ "$RUNS_HERE" = 1 ]; then
  if [ "$(uname -m)" != arm64 ] && [ "$(sysctl -in sysctl.proc_translated 2>/dev/null || true)" != 1 ]; then
    stop "Arthur itself needs a Mac with Apple silicon (M1 or newer): some of its packages no longer support Intel Macs. This Mac can still show and hear for an Arthur that runs elsewhere: run this again with --server ADDRESS."
  fi
  "$PY" -m pip install -q -r "$REPO/requirements.txt" -r "$REPO/requirements-desktop.txt"
else
  "$PY" -m pip install -q -r "$REPO/requirements-desktop.txt"       # only the listening part
fi
if [ -f "$REPO/models/wakeword/arthur.onnx" ]; then                 # your own trained wake word, when there is one
  "$PY" -m pip install -q -r "$REPO/requirements-voice.txt" || ok "voice extras did not install; the offline name check is used instead"
fi
ok "installed into .venv"

# 4. The offline model that hears the name (Vosk, about 40 MB) ------------------------------
step "Wake model"
MODELS="$REPO/models"; MODEL=""; mkdir -p "$MODELS"
for name in vosk-model-small-en-in-0.4 vosk-model-small-en-us-0.15; do
  if [ ! -d "$MODELS/$name" ]; then
    ok "downloading $name"
    if curl -fsSL --retry 2 -o "$WORK/$name.zip" "https://alphacephei.com/vosk/models/$name.zip" \
       && unzip -q "$WORK/$name.zip" -d "$WORK" && [ -d "$WORK/$name" ]; then
      mv "$WORK/$name" "$MODELS/$name"
    else
      ok "could not get $name"
    fi
  fi
  if [ -d "$MODELS/$name" ]; then MODEL="$MODELS/$name"; break; fi
done
if [ -n "$MODEL" ]; then ok "using $(basename "$MODEL")"; else ok "no model: Control+Option+A still works. Run this again later."; fi

# 5. Node.js and Electron -------------------------------------------------------------------
step "Electron"
NODE_DIR="$REPO/.tools/node"
if [ -x "$NODE_DIR/bin/node" ]; then export PATH="$NODE_DIR/bin:$PATH"; fi
if ! command -v npm >/dev/null 2>&1; then
  case "$(uname -m)" in arm64) ARCH=arm64 ;; *) ARCH=x64 ;; esac
  LIST="https://nodejs.org/dist/latest-v24.x"
  LINE=$(curl -fsSL "$LIST/SHASUMS256.txt" | grep "darwin-$ARCH.tar.gz\$")
  FILE=${LINE##* }
  ok "downloading ${FILE%.tar.gz} (kept in .tools, not installed on the system)"
  curl -fsSL --retry 2 -o "$WORK/$FILE" "$LIST/$FILE"
  (cd "$WORK" && printf '%s\n' "$LINE" | shasum -a 256 -c - >/dev/null) || stop "The Node.js download is damaged. Run this again."
  aside "$NODE_DIR"; mkdir -p "$NODE_DIR"
  tar -xzf "$WORK/$FILE" -C "$NODE_DIR" --strip-components 1
  export PATH="$NODE_DIR/bin:$PATH"
fi
(cd "$DESK" && npm install --no-fund --no-audit --loglevel=error && node node_modules/electron/install.js)
SRC="$DESK/node_modules/electron/dist/Electron.app"
[ -d "$SRC" ] || stop "Electron did not install. Run this again; if it repeats, move desktop/node_modules away first."

# 6. Arthur.app: Electron under Arthur's own name, so macOS asks for the microphone for "Arthur". It loads the code
#    from this folder, so a git pull changes nothing in the app and macOS keeps the permission. Rebuilt only when
#    Electron, this folder's place or the recipe below changes.
step "Arthur.app"
RECIPE="1 $(cat "$DESK/node_modules/electron/dist/version") $DESK"
if [ "$(cat "$APP/Contents/Resources/arthur-recipe" 2>/dev/null || true)" != "$RECIPE" ]; then
  osascript -e 'if application id "org.anantam.arthur" is running then tell application id "org.anantam.arthur" to quit' >/dev/null 2>&1 || true
  NEW="$WORK/Arthur.app"
  ditto "$SRC" "$NEW"
  PLIST="$NEW/Contents/Info.plist"
  put() { /usr/libexec/PlistBuddy -c "Delete :$1" "$PLIST" >/dev/null 2>&1 || true; /usr/libexec/PlistBuddy -c "Add :$1 $2 $3" "$PLIST"; }
  put CFBundleName string "Arthur"
  put CFBundleDisplayName string "Arthur"
  put CFBundleIdentifier string "org.anantam.arthur"
  put LSUIElement bool true
  put NSMicrophoneUsageDescription string "Arthur listens for his name and your commands."
  put NSCameraUsageDescription string "Arthur uses the camera only for face sign-in."
  put CFBundleIconFile string "arthur.icns"
  mkdir "$WORK/arthur.iconset"
  for s in 16 32 128 256; do sips -z $s $s "$DESK/assets/icon.png" --out "$WORK/arthur.iconset/icon_${s}x${s}.png" >/dev/null; done
  iconutil -c icns "$WORK/arthur.iconset" -o "$NEW/Contents/Resources/arthur.icns"
  mkdir -p "$NEW/Contents/Resources/app"
  "$PY" - "$DESK" "$NEW/Contents/Resources/app" <<'PYEOF'
import json, pathlib, sys
desk, app = sys.argv[1], pathlib.Path(sys.argv[2])
(app / "package.json").write_text(json.dumps({"name": "arthur-desktop", "productName": "Arthur", "version": "0.1.0", "main": "main.js"}))
(app / "main.js").write_text(f"require({json.dumps(desk + '/main.js')});\n", encoding="utf-8")
PYEOF
  printf '%s' "$RECIPE" > "$NEW/Contents/Resources/arthur-recipe"
  xattr -cr "$NEW"
  codesign --force --deep --sign - "$NEW" 2>/dev/null || stop "Could not sign Arthur.app on this Mac."
  aside "$APP"; mv "$NEW" "$APP"
  ok "made $APP"
else
  ok "up to date"
fi

# 7. Settings -------------------------------------------------------------------------------
step "Settings"
"$PY" - "$CFG" "$PY" "$MODEL" "$SERVER" "$DESK" <<'PYEOF'
import json, pathlib, subprocess, sys
cfg, py, model, server, desk = sys.argv[1:]
p = pathlib.Path(cfg)
d = json.loads(p.read_text(encoding="utf-8-sig"))
check = "try{console.log(require(process.argv[1]).homeAddress(process.argv[2]))}catch(e){console.error(e.message);process.exit(1)}"
r = subprocess.run(["node", "-e", check, desk + "/lib/logic.js", server], capture_output=True, text=True)
if r.returncode:
    sys.exit(f"{server}: {r.stderr.strip()}")
d["aosUrl"], d["python"] = r.stdout.strip(), py
wake = d.setdefault("wake", {})
if model and not pathlib.Path(wake.get("vosk_model") or "/nowhere").is_dir():
    wake["vosk_model"] = model
p.write_text(json.dumps(d, indent=2), encoding="utf-8")
print("   Arthur runs at", d["aosUrl"])
PYEOF
if [ "$RUNS_HERE" = 1 ] && [ ! -f "$REPO/.env" ]; then
  cp "$REPO/.env.example" "$REPO/.env"; chmod 600 "$REPO/.env"
  "$PY" - "$REPO/.env" <<'PYEOF'
import pathlib, secrets, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text(encoding="utf-8")
p.write_text(s.replace("\nDASHBOARD_SECRET=\n", f"\nDASHBOARD_SECRET={secrets.token_urlsafe(32)}\n", 1), encoding="utf-8")
PYEOF
  ok "made .env with a fresh sign-in secret. Moving from another computer? Copy that computer's .env over it instead."
fi

if [ "$LAUNCH" = 1 ]; then
  step "Starting Arthur (look for the red dot in the menu bar)"
  open "$APP"
  ok "macOS asks once if Arthur may use the microphone: choose Allow."
fi
if [ "$RUNS_HERE" = 1 ]; then
  ok "First time? Make your sign-in: cd \"$REPO\" && .venv/bin/python -m app.identity.admin founder yourname \"Your Name\""
fi
printf "\nDone. Say 'Arthur' or press Control+Option+A. Control+Option+M turns the microphone on and off.\n"
