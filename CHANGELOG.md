# Changelog

## v1.1.0 — Numbered Controls, Built-In MCP, Workflows & Safety Modes (2026-12-21)

### Highlights
- **Numbered Control Badges (`show_numbers` / `click_number` / `hide_numbers`)**: Overlay crisp numbered pill badges over visible UI elements and click them deterministically by voice or tool call (e.g. *"show numbers"* → *"click 4"*).
- **Built-in `stdio` MCP Server (`jarvis --mcp`)**: Expose J.A.R.V.I.S.'s live vision, clicking, UI element access, window tiling, numbered badges, stop, and status directly to Claude Code, Codex, Cursor, OpenCode, or Antigravity.
- **Safety / Execution Modes (`full_auto` / `ask_first` / `read_only`)**: Cycle directly from the macOS menu bar or config; `read_only` allows observing and labeling without mutating state, while `ask_first` prompts locally before high-impact actions.
- **Saved Reusable Workflows (`save_workflow` / `run_workflow` / `list_workflows` / `delete_workflow`)**: Store and replay multi-step tool routines under `~/.jarvis/workflows.json` with automatic abort propagation.
- **Self-Diagnostics (`jarvis --doctor [--json]`)**: Instant runtime, permission, AI backend, and optional package check.
- **HUD Self-Exclusion (`NSWindowSharingNone`)**: Keeps the overlay, HUD pill, and Neural Orb invisible to screenshots and live screen capture frames.
- **Fast Post-Action Screen-Change Check**: Appends `"screen_changed"` on `scroll_screen` / `click_at` when the live stream buffer sees a fresh frame change (`120ms` / `220ms`).
- **Contextual & Multilingual Reflexes**: 15-second scroll follow-ups (*"a little more"*, *"scroll back"*), plus instant zero-LLM reflexes in Hindi/Hinglish, Spanish, French, German, Arabic, Chinese, and Japanese.
- **Release Checksums**: GitHub Actions now publishes `SHA256SUMS.txt` alongside `JARVIS-Mac.dmg`, `JARVIS-Windows.exe`, and `JARVIS-Windows-Setup.exe`.

## v1.0.0 — Initial Public Release (2026-12-21)

### Highlights
- **Unified multi-provider brain**: Antigravity (`agy`), Claude Code (`claude`), OpenAI Codex (`codex`), Google Gemini API, Anthropic API, OpenAI API, NVIDIA NIM, custom OpenAI-compatible endpoints (FCC, OpenRouter, Groq, LM Studio, vLLM), and local Ollama — with `auto` discovery and quota failover.
- **Cross-platform macOS & Windows support**: native macOS menu bar app (`ScreenCaptureKit`, Accessibility, Quartz, `CGEventTap`) and Windows system tray app (`mss` multi-monitor DPI-aware capture, `SendInput`/`pyautogui`, `uiautomation`, Win32 window tiling, `GetLastInputInfo` override).
- **Skydive-class UX**: continuous live vision + 50/100/200pt coordinate grids, closed-loop cursor verification, overlay annotations, `⌃⌥C` Circle-to-Ask lasso + AX snap, draggable/clickable Neural-Orb HUD (`always`/`active`/`hidden`), hold-to-talk + hands-free mode, and window tiling reflexes.
- **Speed & control**: zero-LLM instant reflexes, "Your Hands Win" 1.5s HID quiet window + mid-type focus guard, customizable spoken stop words, quiet-time session auto-reset, frontmost-app Whisper context biasing, and post-action state verification.
- **Security & observability**: OS Keychain / Windows Credential Manager secret storage, redacted/rotated daily JSONL ledger with 7-day token/cost summary, pre-dispatch tool argument validation, cached voice previews, and single-instance lock.
- **Easy setup & CI packaging**: first-run CLI + Tkinter GUI Setup Wizard, `scripts/setup.sh`, `scripts/setup.ps1`, `SETUP.md`, `AGENTS.md`, `JARVIS-Mac.dmg`, Windows PyInstaller + Inno Setup scripts, and GitHub Actions release workflow.
