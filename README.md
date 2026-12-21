<div align="center">

# J.A.R.V.I.S.

### **Open-source Skydive-style voice & computer-use AI for macOS and Windows.**

**Talk to your computer. It sees your screen in real time, clicks by name, tiles windows, plays music, reads your email, and gets out of the way the instant you touch your mouse.**

[![License: MIT](https://img.shields.io/badge/License-MIT-00E0FF.svg)](LICENSE)
[![Platforms](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows-111827.svg)](SETUP.md)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/Tests-77%20passing-10B981.svg)](tests/)

**Bring the subscription you already pay for:** `Antigravity` · `Claude Code` · `Codex` · **OR** any API key (`Gemini` / `Anthropic` / `OpenAI` / `NVIDIA NIM` / `OpenAI-Compat`) · **OR** `100% Offline Ollama`

[Download `.dmg` / `.exe`](https://github.com/AzizMatkawala/J.A.R.V.I.S/releases/latest) · [10-Second AI Agent Setup](#set-it-up-in-1-sentence-with-your-ai-agent) · [Why J.A.R.V.I.S.?](#how-it-compares) · [Try Saying These](#try-saying-these)

</div>

---

## Why J.A.R.V.I.S.?

Most computer-use agents either lock you into a \$200/mo plan, burn API credits on every *"scroll down"*, or hijack your cursor and refuse to let go.

**J.A.R.V.I.S. fixes all three:**

- **Share your existing plan (zero extra API bill):** Connects directly to your local **Antigravity (`agy`)**, **Claude Code (`claude`)**, or **OpenAI Codex (`codex`)** CLI — plus automatic failover to BYO API keys (stored in **macOS Keychain / Windows Credential Manager**) or **local Ollama**.
- **Zero-LLM Reflexes (instant, free):** Unambiguous commands like *"scroll down"*, *"pause music"*, *"volume 30"*, *"put Chrome on the left half"*, and *"click Save"* execute in milliseconds without calling an LLM at all.
- **"Your Hands Win" Override:** Move your mouse, press a key, scroll, switch windows mid-typing, hit **`Esc × 2`**, or say a stop word (`bas`, `stop listening`, `ruko`, `bye`) — J.A.R.V.I.S. yields immediately.

---

## How It Compares

| Feature | J.A.R.V.I.S. | Typical Paid Desktop Agents | Raw API Wrappers |
|---|---|---|---|
| **macOS (`.dmg`) & Windows (`.exe`)** | ✅ | Varies | Usually macOS-only |
| **Share `agy` / `claude` / `codex` plan** | ✅ | ❌ | ❌ |
| **BYO API key (Keychain / Cred Manager)** | ✅ | ❌ | Plaintext `.env` |
| **100% offline local models (Ollama)** | ✅ | ❌ | Rare |
| **Live screen stream + closed-loop click verify** | ✅ (`ScreenCaptureKit` / `mss`) | ✅ | Static screenshots |
| **AX / UIA element + Playwright DOM clicking** | ✅ | Partial | Coordinates only |
| **Zero-LLM instant reflexes** | ✅ | ❌ | ❌ |
| **Circle-to-Ask (`⌃⌥C` lasso + AX snap)** | ✅ | ✅ | ❌ |
| **"Your Hands Win" 1.5s HID + focus guard** | ✅ | Partial | ❌ |
| **System audio listening + voiceprint check** | ✅ (macOS) | ❌ | ❌ |
| **1-sentence AI agent setup (`SETUP.md`)** | ✅ | ❌ | ❌ |
| **Built-in `stdio` MCP server (`jarvis --mcp`)** | ✅ | Rare | Rare |
| **Numbered control badges (`"show numbers"` / `"click 3"`)** | ✅ | Rare | ❌ |
| **Reusable workflows + Safety Modes (`Full Auto` / `Ask First` / `Read-Only`)** | ✅ | Partial | ❌ |
| **License & price** | **MIT · Free** | Subscription / per-token | Per-token |

---

## Set It Up in 1 Sentence With Your AI Agent

Open **Antigravity**, **Claude Code**, or **Codex** inside a clone of this repo and paste:

> **`Read SETUP.md and AGENTS.md and set up J.A.R.V.I.S. on my computer.`**

Prefer downloading or running a script?

- **Prebuilt apps:** Download **`JARVIS-Mac.dmg`** or **`JARVIS-Windows-Setup.exe`** from GitHub Releases — see [SETUP.md](SETUP.md).
- **One-command macOS:** `./scripts/setup.sh`
- **One-command Windows:** `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1`

On first launch, the **Setup Wizard** opens automatically, detects every CLI / API key / Ollama server already on your computer, and lets you connect in one click.

---

## Try Saying These

| You say | What happens |
|---|---|
| *"Scroll down a bit"* / *"Next song"* / *"Volume 40"* | Executes locally in milliseconds via **zero-LLM reflex** + reads back verified state |
| *"Put Chrome on the left half"* / *"Maximize VS Code"* | Snaps window via AX / Win32 & verifies resulting bounds |
| *Circle any button with `⌃⌥C` → "What does this do?"* | Crops region, snaps to the UI control, and answers with vision |
| *"Click the Submit button"* / *"Pause Spotify"* | Element-first Accessibility / media control (no pixel guessing) |
| *"Show numbers"* → *"Click 4"* | Overlays numbered pill badges on visible controls for deterministic clicking |
| *"A little more"* / *"Scroll back"* | 15s contextual scroll reflex (also works in Hindi/Hinglish, Spanish, French, German, Arabic, Chinese, Japanese) |
| *"Run workflow morning"* | Executes saved multi-step routines from `~/.jarvis/workflows.json` |
| *"Show me where the export button is"* | Draws glowing reticle pointer, arrow, circle, or floating note on screen |
| *"What's playing on my Mac right now?"* | Captures & transcribes speaker output via `ScreenCaptureKit` |
| *"Read my latest unread emails and draft a reply"* | Checks Gmail & saves a draft (never sends unconfirmed) |
| *"Bas"* / *"Stop listening"* / **`Esc × 2`** | Immediately halts speech and desktop control |

---

## Core Capabilities

- **Skydive-Style Vision & Overlay:** Continuous `ScreenCaptureKit` (macOS) / DPI-aware multi-monitor `mss` (Windows) capture with 50/100/200pt coordinate grids, closed-loop cursor convergence check, pointer reticle, click pulse, arrows, circles, notes, sketches, and a draggable, clickable **Neural-Orb HUD** (`Always on screen`, `Only while active`, or `Hidden`).
- **Smart Voice Pipeline:** Local `faster-whisper` STT dynamically biased with the active window title and visible UI labels, neural British TTS (`edge-tts`) with **locally cached voice previews**, **Hold-to-Talk** (release to send) + quick-tap hands-free mode, speaker voiceprint verification, and optional offline `"Jarvis"` wake word.
- **Dual-Lane Concurrency:** Serialized `screen` lane (GUI actions never collide) + parallel `background` lane (emails, Calendar, Reminders, media, shell lookups run simultaneously).
- **Persistent, Budgeted Memory & Audit Ledger:** Relevance/recency-scored memory (`~/.jarvis/memory.json`, capped to `memory_token_budget`), **quiet-time session auto-reset** (`30s` / `45s` / `90s` / `3m` / `Off`), and a **7-day Activity & Token/Cost Summary** (`~/.jarvis/ledger/YYYY-MM-DD.jsonl`) with automatic secret redaction and 30-day retention pruning.
- **Keyboard Shortcuts:**
  - **Talk (Hold-to-Talk / Tap hands-free):** `Return + Space` (macOS) · `Ctrl + Alt + Space` (Windows)
  - **Circle-to-Ask:** `⌃⌥C` (macOS) · Tray menu (Windows)
  - **Abort immediately:** `Esc × 2` · Stop button · customizable stop words

### CLI Flags
```bash
jarvis --setup          # Interactive terminal setup wizard
jarvis --setup-gui      # Graphical setup wizard
jarvis --cli            # Terminal chat + :voice mode
jarvis --doctor         # Self-diagnostics (--json for machine-readable output)
jarvis --mcp            # Expose J.A.R.V.I.S. desktop control as a stdio MCP server
jarvis --preload        # Pre-download offline Whisper model
jarvis --auth-gmail     # Standalone Gmail OAuth setup
```

---

## Contributing & Community

Found a bug or built a cool reflex/provider? See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

If J.A.R.V.I.S. saved you time or money, **consider starring the repo** so more people can run an open-source Skydive-class assistant on their own hardware.

## License

MIT — see [LICENSE](LICENSE).
