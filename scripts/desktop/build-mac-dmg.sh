#!/bin/bash
# Makes desktop/dist/Arthur.dmg: Arthur as one ordinary Mac app that needs nothing else installed (ADR-0031).
#   bash scripts/desktop/build-mac-dmg.sh        on a Mac with Apple silicon, Node.js and git; .github/workflows/mac.yml
#                                                runs it
# Inside the app: Electron, this commit's code (git archive, so never a .env or data), its own Python with the
# packages, the offline wake word model and the face models. What the app saves goes to ~/Library/Application Support/Arthur.
# Written for the bash 3.2 that comes with macOS.
set -euo pipefail

PY_TAG=20261215
PY_NAME="cpython-3.12.16+$PY_TAG-aarch64-apple-darwin-install_only_stripped.tar.gz"
PY_SHA=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255
VOSK=vosk-model-small-en-in-0.4

REPO=$(cd "$(dirname "$0")/../.." && pwd)
DESK="$REPO/desktop"
CACHE="$REPO/.cache/dmg"
step() { printf '\n== %s\n' "$1"; }
stop() { printf '\n%s\n' "$1" >&2; exit 1; }
[ "$(uname -s)-$(uname -m)" = Darwin-arm64 ] || stop "This builds on a Mac with Apple silicon."
mkdir -p "$CACHE" "$DESK/dist"
WORK=$(mktemp -d "$CACHE/build-XXXXXX")
trap 'rm -rf -- "${WORK:?}"' EXIT
APP="$WORK/Arthur.app"; RES="$APP/Contents/Resources"; PLIST="$APP/Contents/Info.plist"

step "Electron"
(cd "$DESK" && npm ci --no-fund --no-audit --loglevel=error && node node_modules/electron/install.js)
ditto "$DESK/node_modules/electron/dist/Electron.app" "$APP"

step "Arthur's code"
COMMIT=$(git -C "$REPO" rev-parse --short HEAD)
VERSION=$(git -C "$REPO" show -s --format=%cd --date=format:%Y.%-m.%-d HEAD)
mkdir -p "$RES/arthur" "$RES/app" "$RES/models"
git -C "$REPO" archive HEAD app tools .env.example | tar -xf - -C "$RES/arthur"
git -C "$REPO" archive HEAD desktop | tar -xf - -C "$WORK"
for f in "$WORK"/desktop/*.js "$WORK"/desktop/*.html "$WORK"/desktop/*.json "$WORK/desktop/lib" "$WORK/desktop/assets"; do cp -R "$f" "$RES/app/"; done
printf '%s %s\n' "$VERSION" "$COMMIT" > "$RES/arthur/VERSION"

step "Python and the packages"
if ! printf '%s  %s\n' "$PY_SHA" "$CACHE/$PY_NAME" | shasum -a 256 -c - >/dev/null 2>&1; then
  curl -fsSL --retry 3 -o "$CACHE/$PY_NAME" "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_TAG/$PY_NAME"
  printf '%s  %s\n' "$PY_SHA" "$CACHE/$PY_NAME" | shasum -a 256 -c - || stop "The Python download is not the expected one."
fi
tar -xzf "$CACHE/$PY_NAME" -C "$RES"                                  # makes Resources/python
PY="$RES/python/bin/python3"
"$PY" -m pip install -q --disable-pip-version-check --no-compile --only-binary=:all: --no-binary=srt -r "$REPO/requirements.txt" -r "$REPO/requirements-desktop.txt"
"$PY" -m pip uninstall -q -y ruff pytest pluggy iniconfig

step "The models that work offline"
curl -fsSL --retry 3 -o "$WORK/vosk.zip" "https://alphacephei.com/vosk/models/$VOSK.zip"
unzip -q "$WORK/vosk.zip" -d "$RES/models"
[ -d "$RES/models/$VOSK" ] || stop "The wake word model did not unpack."
(cd "$RES/arthur" && FACE_MODEL_DIR="$RES/models/face" PYTHONDONTWRITEBYTECODE=1 "$PY" -m app.identity.face_models)
# Compiled now: the app never writes inside itself. "unchecked" because copying the app may change file times.
"$PY" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$RES/arthur" "$RES/python/lib" >/dev/null || true

step "Name, icon and signature"
put() { /usr/libexec/PlistBuddy -c "Delete :$1" "$PLIST" >/dev/null 2>&1 || true; /usr/libexec/PlistBuddy -c "Add :$1 $2 $3" "$PLIST"; }
put CFBundleName string "Arthur"
put CFBundleDisplayName string "Arthur"
put CFBundleIdentifier string "org.anantam.arthur"
put CFBundleShortVersionString string "$VERSION"
put CFBundleVersion string "$VERSION"
put LSUIElement bool true
put LSMinimumSystemVersion string "14.0"                              # onnxruntime and psycopg need it
put NSMicrophoneUsageDescription string "Arthur listens for his name and your commands."
put NSCameraUsageDescription string "Arthur uses the camera only for face sign-in."
put CFBundleIconFile string "arthur.icns"
mkdir "$WORK/arthur.iconset"
for s in 16 32 128 256; do sips -z $s $s "$DESK/assets/icon.png" --out "$WORK/arthur.iconset/icon_${s}x${s}.png" >/dev/null; done
iconutil -c icns "$WORK/arthur.iconset" -o "$RES/arthur.icns"
xattr -cr "$APP"
# No Apple account: signed "ad hoc". The requirement names the app instead of this exact build, so macOS can keep the
# microphone permission when a newer Arthur replaces it.
codesign --force --deep --sign - "$APP"
codesign --force --sign - -r='designated => identifier "org.anantam.arthur"' "$APP"
codesign --verify --deep --strict "$APP"

step "The disk image"
mkdir "$WORK/out"
(cd "$DESK" && npx --no-install electron-builder --mac dmg --arm64 --prepackaged "$APP" --publish never -c.directories.output="$WORK/out")
mv -f "$WORK/out/Arthur.dmg" "$DESK/dist/Arthur.dmg"
hdiutil verify -quiet "$DESK/dist/Arthur.dmg"
ls -lh "$DESK/dist/Arthur.dmg"
