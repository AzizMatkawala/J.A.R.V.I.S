#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$HOME/Applications/JARVIS.app"
PLIST_PATH="$HOME/Library/LaunchAgents/com.local.jarvis.plist"
UID_NUM="$(id -u)"

launchctl bootout "gui/$UID_NUM/com.local.jarvis" >/dev/null 2>&1 || true
rm -f "$PLIST_PATH"
rm -rf "$APP_DIR"

echo "JARVIS.app and LaunchAgent removed."
