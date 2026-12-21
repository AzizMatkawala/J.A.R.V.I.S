# Changelog

## v1.0.0 — Initial Public Release (2026-12-21)

### Highlights
- **Unified multi-provider brain**: Antigravity (`agy`), Claude Code (`claude`), OpenAI Codex (`codex`), Google Gemini API, Anthropic API, OpenAI API, NVIDIA NIM, custom OpenAI-compatible endpoints (FCC, OpenRouter, Groq, LM Studio, vLLM), and local Ollama — with `auto` discovery and quota failover.
- **Cross-platform macOS & Windows support**: native macOS menu bar app (`ScreenCaptureKit`, Accessibility, Quartz, `CGEventTap`) and Windows system tray app (`mss` multi-monitor DPI-aware capture, `SendInput`/`pyautogui`, `uiautomation`, Win32 window tiling, `GetLastInputInfo` override).
- **Skydive-class UX**: continuous live vision + 50/100/200pt coordinate grids, closed-loop cursor verification, overlay annotations, `⌃⌥C` Circle-to-Ask lasso + AX snap, draggable/clickable Neural-Orb HUD (`always`/`active`/`hidden`), hold-to-talk + hands-free mode, and window tiling reflexes.
- **Speed & control**: zero-LLM instant reflexes, "Your Hands Win" 1.5s HID quiet window + mid-type focus guard, customizable spoken stop words, quiet-time session auto-reset, frontmost-app Whisper context biasing, and post-action state verification.
- **Security & observability**: OS Keychain / Windows Credential Manager secret storage, redacted/rotated daily JSONL ledger with 7-day token/cost summary, pre-dispatch tool argument validation, cached voice previews, and single-instance lock.
- **Easy setup & CI packaging**: first-run CLI + Tkinter GUI Setup Wizard, `scripts/setup.sh`, `scripts/setup.ps1`, `SETUP.md`, `AGENTS.md`, `JARVIS-Mac.dmg`, Windows PyInstaller + Inno Setup scripts, and GitHub Actions release workflow.
