# J.A.R.V.I.S. Easy Setup Guide

Choose whichever setup method is easiest for you:

---

## Option A: Download the App (No coding required)

### macOS (`JARVIS-Mac.dmg`)
1. Download **`JARVIS-Mac.dmg`** from the GitHub Releases page.
2. Double-click it and drag **JARVIS** into **Applications**.
3. Open **JARVIS** from Applications (if macOS says it cannot verify an unsigned app, go to **System Settings → Privacy & Security → Open Anyway** once).
4. Grant **Microphone**, **Accessibility**, and **Screen Recording** when prompted.
5. The **Setup Wizard** opens automatically on first launch — pick your AI brain and press **Save & Launch**.

### Windows (`JARVIS-Windows-Setup.exe` or `JARVIS-Windows.exe`)
1. Download **`JARVIS-Windows-Setup.exe`** (installer) or **`JARVIS-Windows.exe`** (portable) from the GitHub Releases page.
2. Run it (if Windows SmartScreen shows *Unknown publisher*, click **More info → Run anyway**).
3. On first launch, the **Setup Wizard** opens automatically — pick your AI brain and click **Save & Launch**.
4. J.A.R.V.I.S. sits in your system tray — press **`Ctrl + Alt + Space`** to speak!

---

## Option B: Let Your AI Agent Set It Up (1 sentence)

Open **Antigravity**, **Claude Code**, or **Codex** inside this cloned repo and paste:

> Read `SETUP.md` and `AGENTS.md` and set up J.A.R.V.I.S. on my computer.

---

## Option C: One-Command Terminal Setup

### macOS
```bash
git clone https://github.com/AzizMatkawala/J.A.R.V.I.S.git && cd J.A.R.V.I.S
chmod +x scripts/setup.sh && ./scripts/setup.sh
```

### Windows (PowerShell)
```powershell
git clone https://github.com/AzizMatkawala/J.A.R.V.I.S.git; cd J.A.R.V.I.S
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

---

## Connecting Your AI Brain

You can switch anytime from the menu bar/tray (**`Setup Wizard / Connect AI Brain...`**) or run `jarvis --setup`:

| Mode | Provider | Cost / Notes |
|---|---|---|
| Shared subscription CLI | **Antigravity (`agy`)** | Shares your Antigravity plan (persistent fast pipe) |
| Shared subscription CLI | **Claude Code (`claude`)** | Shares your Claude subscription via `claude -p` |
| Shared subscription CLI | **OpenAI Codex (`codex`)** | Shares your ChatGPT/Codex plan via `codex exec` |
| BYO API key | **Google Gemini API** | Key saved in OS Keychain / Credential Manager |
| BYO API key | **Anthropic API** | Key saved in OS Keychain / Credential Manager |
| BYO API key | **OpenAI API** | Key saved in OS Keychain / Credential Manager |
| BYO API key | **NVIDIA NIM API** | Key saved in OS Keychain / Credential Manager |
| BYO / proxy endpoint | **Custom OpenAI-Compat** | Works with FCC, OpenRouter, Groq, LM Studio, vLLM |
| 100% offline local | **Ollama** | Free & private (auto-detects `http://127.0.0.1:11434`) |

> All API keys are saved in **macOS Keychain** or **Windows Credential Manager** — never plaintext in `~/.jarvis/config.json`.

---

## Persistent macOS Permissions (Optional)

If you rebuild `JARVIS.app` on macOS, run this once so macOS never resets Accessibility/Mic/Screen grants:

```bash
./scripts/create_signing_cert.sh
./scripts/install_app.sh
```

---

## Building Installers Yourself

- **macOS DMG**: `./packaging/build_mac_dmg.sh` → produces `dist/JARVIS-Mac.dmg`
- **Windows EXE**: `powershell -ExecutionPolicy Bypass -File packaging\build_win_exe.ps1` → produces `dist/JARVIS-Windows.exe` (+ `JARVIS-Windows-Setup.exe` if Inno Setup is installed)
- **Automated Releases**: Push a Git tag like `git tag v1.1.0 && git push origin v1.1.0` — GitHub Actions builds and publishes `.dmg`, `.exe`, and `SHA256SUMS.txt` automatically.

## Diagnostics & Built-In MCP Server

```bash
jarvis --doctor           # Inspect OS, permissions, AI backends, and optional packages
jarvis --doctor --json    # Machine-readable diagnostics
jarvis --mcp              # Run J.A.R.V.I.S. as a stdio MCP server for Claude Code, Codex, Cursor, or Antigravity
```
