#!/usr/bin/env bash
set -euo pipefail

# Builds dist/JARVIS-Mac.dmg on macOS.
# Uses PyInstaller if installed; otherwise packages a clean launcher .app bundle
# that boots JARVIS directly with the local Python framework & virtualenv.

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="$PROJECT_DIR/dist"
STAGE_DIR="$DIST_DIR/dmg_stage"
DMG_PATH="$DIST_DIR/JARVIS-Mac.dmg"
APP_BUNDLE="$STAGE_DIR/JARVIS.app"
SIGN_ID="${JARVIS_CODESIGN_IDENTITY:-}"

if [[ -z "$SIGN_ID" ]] && /usr/bin/security find-identity -v -p codesigning "$HOME/Library/Keychains/login.keychain-db" 2>/dev/null | grep -Fq '"JARVIS Local Signer"'; then
  SIGN_ID="JARVIS Local Signer"
fi
if [[ -z "$SIGN_ID" ]]; then
  SIGN_ID="-"
fi

rm -rf "$STAGE_DIR" "$DMG_PATH"
mkdir -p "$STAGE_DIR"

if [[ -x "$PROJECT_DIR/.venv/bin/pyinstaller" ]]; then
  echo "Building standalone JARVIS.app with PyInstaller..."
  "$PROJECT_DIR/.venv/bin/pyinstaller" --noconfirm --clean \
    --distpath "$STAGE_DIR" \
    --workpath "$PROJECT_DIR/build/pyinstaller_mac" \
    "$PROJECT_DIR/packaging/jarvis_mac.spec"
  # Remove extra onedir folder so the DMG only displays JARVIS.app, Applications, and SETUP.md
  rm -rf "$STAGE_DIR/JARVIS"
else
  echo "PyInstaller not installed — packaging lightweight JARVIS.app installer bundle..."
  mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources/app"

  # Copy clean source (no venv/secrets/build artifacts)
  /usr/bin/rsync -a \
    --exclude '.git' \
    --exclude '.venv' \
    --exclude 'dist' \
    --exclude 'build' \
    --exclude '__pycache__' \
    --exclude '.pytest_cache' \
    --exclude '*.log' \
    --exclude 'config.json' \
    --exclude 'token.json' \
    --exclude 'credentials.json' \
    --exclude 'memory.json' \
    "$PROJECT_DIR/jarvis" \
    "$PROJECT_DIR/scripts" \
    "$PROJECT_DIR/pyproject.toml" \
    "$PROJECT_DIR/requirements.txt" \
    "$PROJECT_DIR/config.example.json" \
    "$PROJECT_DIR/README.md" \
    "$PROJECT_DIR/SETUP.md" \
    "$PROJECT_DIR/AGENTS.md" \
    "$PROJECT_DIR/LICENSE" \
    "$APP_BUNDLE/Contents/Resources/app/"

  cat > "$APP_BUNDLE/Contents/MacOS/JARVIS" <<'LAUNCHER'
#!/usr/bin/env bash
set -euo pipefail

BUNDLE_RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
APP_SRC="$BUNDLE_RES/app"
RUNTIME_DIR="$HOME/.jarvis/runtime"
VENV_PY="$RUNTIME_DIR/.venv/bin/python"

if [[ ! -x "$VENV_PY" ]]; then
  mkdir -p "$RUNTIME_DIR"
  cp -R "$APP_SRC"/* "$RUNTIME_DIR/"
  PYTHON_BIN="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3)"
  /usr/bin/osascript -e 'display notification "Installing J.A.R.V.I.S. runtime (first launch only)..." with title "J.A.R.V.I.S."' >/dev/null 2>&1 || true
  "$PYTHON_BIN" -m venv "$RUNTIME_DIR/.venv"
  "$RUNTIME_DIR/.venv/bin/pip" install --upgrade pip >/dev/null
  "$RUNTIME_DIR/.venv/bin/pip" install "$RUNTIME_DIR" >/dev/null
fi

exec "$VENV_PY" -m jarvis.app "$@"
LAUNCHER
  chmod +x "$APP_BUNDLE/Contents/MacOS/JARVIS"

  cat > "$APP_BUNDLE/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleExecutable</key>
  <string>JARVIS</string>
  <key>CFBundleIdentifier</key>
  <string>com.local.jarvis</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>JARVIS</string>
  <key>CFBundleDisplayName</key>
  <string>J.A.R.V.I.S.</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.0</string>
  <key>LSUIElement</key>
  <true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>JARVIS needs microphone access to transcribe your voice commands locally.</string>
  <key>NSAppleEventsUsageDescription</key>
  <string>JARVIS uses Apple Events to control apps, volume, and media playback.</string>
  <key>NSScreenCaptureUsageDescription</key>
  <string>JARVIS uses Screen Recording for live screen vision and system audio capture.</string>
</dict>
</plist>
PLIST
fi

/usr/bin/codesign --force --deep --sign "$SIGN_ID" "$APP_BUNDLE"
ln -s /Applications "$STAGE_DIR/Applications"
cp -f "$PROJECT_DIR/SETUP.md" "$STAGE_DIR/SETUP.md"

/usr/bin/hdiutil create \
  -volname "J.A.R.V.I.S." \
  -srcfolder "$STAGE_DIR" \
  -ov \
  -format UDZO \
  "$DMG_PATH"

rm -rf "$STAGE_DIR"
echo "Built $DMG_PATH ($(du -h "$DMG_PATH" | cut -f1))."
