#!/usr/bin/env bash
set -euo pipefail

# One-command setup for J.A.R.V.I.S. on macOS.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

PYTHON_BIN="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3 || true)"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Python 3.11+ is required. Install it from https://www.python.org/downloads/ or via Homebrew: brew install python@3.13" >&2
  exit 1
fi

if [[ ! -x ".venv/bin/python" ]]; then
  echo "Creating virtual environment..."
  "$PYTHON_BIN" -m venv .venv
fi

echo "Installing J.A.R.V.I.S. dependencies..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"

echo "Preloading offline Whisper speech model (base.en)..."
.venv/bin/python -m jarvis.app --preload || true

echo "Launching J.A.R.V.I.S. Setup Wizard..."
.venv/bin/python -m jarvis.app --setup

echo "Installing macOS menu bar app (~/Applications/JARVIS.app)..."
chmod +x scripts/install_app.sh scripts/create_signing_cert.sh
./scripts/install_app.sh

echo ""
echo "Done! Grant Microphone, Accessibility, and Screen Recording when prompted."
echo "Press Return + Space anytime to speak to J.A.R.V.I.S."
