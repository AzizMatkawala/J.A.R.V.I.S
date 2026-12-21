# AGENTS.md — Automated Setup & Developer Guide

If a user asks you to set up J.A.R.V.I.S., follow these steps exactly:

1. Check OS (`uname -s` or PowerShell `$env:OS`) and Python `>= 3.11`.
2. Create a virtual environment `.venv` inside the repo root and install editable package + dev deps:
   - macOS: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`
   - Windows: `python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e ".[dev]"`
3. Preload the offline Whisper STT model:
   - macOS: `.venv/bin/python -m jarvis.app --preload`
   - Windows: `.\.venv\Scripts\python.exe -m jarvis.app --preload`
4. Verify tests pass: `pytest -q` (run inside `.venv`).
5. Detect which AI backends the user already has (`agy`, `claude`, `codex`, `ollama`, or API key env vars) and configure `~/.jarvis/config.json` (never write plaintext secrets if OS Keychain/Credential Manager works — use `jarvis.keychain.set_secret()` or guide them through `jarvis --setup`).
6. On macOS, run `./scripts/create_signing_cert.sh` (optional, recommended so rebuilds preserve TCC grants) and `./scripts/install_app.sh`, then remind the user to enable **Microphone**, **Accessibility**, and **Screen Recording** for `~/Applications/JARVIS.app`.
7. On Windows, launch `.\.venv\Scripts\python.exe -m jarvis.app` or build `dist/JARVIS-Windows.exe` via `packaging/build_win_exe.ps1`.
8. Never commit `~/.jarvis/*`, `config.json`, `credentials.json`, `token.json`, `memory.json`, `.log`, or API keys.

## Architecture Notes
- `jarvis/app.py`: Entry point, macOS menu bar UI, global hotkeys, single-instance lock, Safety Mode toggle, CLI (`--cli`, `--setup`, `--setup-gui`, `--doctor [--json]`, `--mcp`, `--preload`, `--auth-gmail`).
- `jarvis/mcp_server.py`: Built-in `stdio` MCP server (`jarvis-desktop`) exposing vision, clicking, element control, window tiling, numbered badges, stop, and status.
- `jarvis/doctor.py`: Read-only diagnostics (`jarvis --doctor [--json]`).
- `jarvis/workflows.py`: Saved reusable multi-step desktop workflows (`~/.jarvis/workflows.json`).
- `jarvis/win_app.py` & `jarvis/win_platform.py`: Windows tray app, `mss` capture, `SendInput`/`pyautogui`, `uiautomation`, Win32 window tiling, `GetLastInputInfo` human-override guard.
- `jarvis/llm.py`, `jarvis/cli_providers.py`, `jarvis/api_providers.py`: Unified multi-provider brain (`antigravity`, `claude_code`, `codex`, `gemini_api`, `anthropic_api`, `openai_api`, `nvidia_nim`, `openai_compat`, `ollama`).
- `jarvis/reflexes.py`: Zero-LLM instant commands, numbered controls, 15s contextual scroll follow-ups, multilingual reflexes, & customizable stop words.
- `jarvis/hands_guard.py`: "Your Hands Win" 1.5s activity guard + mid-type focus loss detection.
- `jarvis/keychain.py`: macOS Keychain & Windows Credential Manager (`keyring`).
- `jarvis/setup_wizard.py`: First-run CLI & Tkinter GUI setup wizard.
- `jarvis/ledger.py`: Daily `.jsonl` ledger with estimated tokens/cost and 7-day summary.
