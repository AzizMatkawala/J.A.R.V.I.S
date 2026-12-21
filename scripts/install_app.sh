#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
SITE_PACKAGES="$PROJECT_DIR/.venv/lib/python3.13/site-packages"
FRAMEWORK_PYTHON="/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python"
APP_DIR="$HOME/Applications/JARVIS.app"
PLIST_PATH="$HOME/Library/LaunchAgents/com.local.jarvis.plist"
LOG_DIR="$HOME/.jarvis"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Error: virtualenv python not found at $PYTHON_BIN" >&2
  exit 1
fi

if [[ ! -x "$FRAMEWORK_PYTHON" ]]; then
  FRAMEWORK_PYTHON="$($PYTHON_BIN -c 'import os, sys; print(os.path.realpath(sys.executable))')"
fi

mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources" "$HOME/Library/LaunchAgents" "$LOG_DIR"

# Prefer a stable self-signed Keychain Code Signing identity so rebuilds never wipe macOS TCC grants.
CERT_NAME="${JARVIS_CODESIGN_IDENTITY:-JARVIS Local Signer}"
SIGN_IDENTITY=""
if /usr/bin/security find-identity -v -p codesigning "$HOME/Library/Keychains/login.keychain-db" 2>/dev/null | grep -Fq "\"$CERT_NAME\""; then
  SIGN_IDENTITY="$CERT_NAME"
fi

# With a real Keychain certificate, rebuilds keep the same designated requirement;
# with ad-hoc fallback, only build if missing or invalid so TCC isn't reset unnecessarily.
if [[ -n "$SIGN_IDENTITY" ]] || [[ ! -x "$APP_DIR/Contents/MacOS/JARVIS" ]] || ! /usr/bin/codesign -v "$APP_DIR" >/dev/null 2>&1; then
  cp -f "$FRAMEWORK_PYTHON" "$APP_DIR/Contents/MacOS/JARVIS"
  chmod +x "$APP_DIR/Contents/MacOS/JARVIS"

  cat > "$APP_DIR/Contents/Resources/sitecustomize.py" <<'EOF'
import os
import sys

if os.environ.pop("JARVIS_BUNDLE_BOOT", None) == "1" and len(sys.argv) == 1:
    from jarvis.app import main
    raise SystemExit(main([]))
EOF

  cat > "$APP_DIR/Contents/Info.plist" <<EOF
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
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>0.1.0</string>
  <key>LSUIElement</key>
  <true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>JARVIS needs microphone access to transcribe your voice commands locally.</string>
  <key>NSAppleEventsUsageDescription</key>
  <string>JARVIS uses Apple Events to adjust system volume and open applications.</string>
  <key>LSEnvironment</key>
  <dict>
    <key>PATH</key>
    <string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONPATH</key>
    <string>$APP_DIR/Contents/Resources:$PROJECT_DIR:$SITE_PACKAGES</string>
    <key>JARVIS_BUNDLE_BOOT</key>
    <string>1</string>
  </dict>
</dict>
</plist>
EOF

  if [[ -n "$SIGN_IDENTITY" ]]; then
    /usr/bin/codesign --force --deep --sign "$SIGN_IDENTITY" "$APP_DIR"
    echo "Signed $APP_DIR with Keychain identity '$SIGN_IDENTITY' (TCC-persistent)."
  else
    /usr/bin/codesign --force --deep --sign - "$APP_DIR"
    echo "Signed ad-hoc. Tip: run ./scripts/create_signing_cert.sh once so rebuilds keep macOS permissions."
  fi
fi

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.jarvis</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/open</string>
    <string>-W</string>
    <string>-a</string>
    <string>$APP_DIR</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$LOG_DIR/stdout.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/stderr.log</string>
</dict>
</plist>
EOF

UID_NUM="$(id -u)"
pkill -f "JARVIS.app/Contents/MacOS/JARVIS" >/dev/null 2>&1 || true
pkill -f "jarvis.app" >/dev/null 2>&1 || true
launchctl bootout "gui/$UID_NUM/com.local.jarvis" >/dev/null 2>&1 || true
sleep 1
launchctl bootstrap "gui/$UID_NUM" "$PLIST_PATH"
launchctl kickstart -k "gui/$UID_NUM/com.local.jarvis" >/dev/null 2>&1 || /usr/bin/open -a "$APP_DIR"

echo "Installed and launched $APP_DIR via LaunchAgent ($PLIST_PATH)."