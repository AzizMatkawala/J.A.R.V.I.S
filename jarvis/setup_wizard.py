"""First-run CLI & cross-platform Tkinter GUI Setup Wizard for J.A.R.V.I.S."""

from __future__ import annotations

import logging
import subprocess
import sys
from typing import Any

import httpx

from jarvis.cli_providers import ClaudeCodeCLIClient, CodexCLIClient
from jarvis.config import JarvisConfig, save_config
from jarvis.llm import AntigravityCLIClient

logger = logging.getLogger(__name__)

PROVIDER_OPTIONS: list[tuple[str, str]] = [
    ("auto", "Auto (best available CLI -> API key -> local Ollama)"),
    ("antigravity", "Antigravity CLI (agy) — share your subscription"),
    ("claude_code", "Claude Code CLI (claude) — share your subscription"),
    ("codex", "OpenAI Codex CLI (codex) — share your subscription"),
    ("gemini_api", "Google Gemini API key (stored in OS Keychain)"),
    ("anthropic_api", "Anthropic Claude API key (stored in OS Keychain)"),
    ("openai_api", "OpenAI API key (stored in OS Keychain)"),
    ("nvidia_nim", "NVIDIA NIM API key (free tier available)"),
    ("openai_compat", "Custom OpenAI-compatible URL (FCC / OpenRouter / LM Studio)"),
    ("ollama", "Local Ollama (100% offline, free)"),
]


def detect_available_providers(cfg: JarvisConfig) -> list[dict[str, Any]]:
    """Probe installed CLI agents, configured API keys, and local LLM servers."""
    results: list[dict[str, Any]] = []

    agy = AntigravityCLIClient(model=cfg.resolved_antigravity_model(), agy_path=cfg.agy_path)
    agy_ok, agy_msg = agy.auth_status()
    results.append({"id": "antigravity", "label": "Antigravity CLI (agy)", "ready": agy_ok, "detail": agy_msg})

    claude = ClaudeCodeCLIClient(model=cfg.claude_model, claude_path=cfg.claude_path)
    c_ok, c_msg = claude.auth_status()
    results.append({"id": "claude_code", "label": "Claude Code CLI (claude)", "ready": c_ok, "detail": c_msg})

    codex = CodexCLIClient(model=cfg.codex_model, codex_path=cfg.codex_path)
    x_ok, x_msg = codex.auth_status()
    results.append({"id": "codex", "label": "OpenAI Codex CLI (codex)", "ready": x_ok, "detail": x_msg})

    results.append({
        "id": "gemini_api",
        "label": "Google Gemini API key",
        "ready": bool(cfg.resolved_gemini_api_key()),
        "detail": "Key saved" if cfg.resolved_gemini_api_key() else "Not set",
    })
    results.append({
        "id": "anthropic_api",
        "label": "Anthropic API key",
        "ready": bool(cfg.resolved_anthropic_api_key()),
        "detail": "Key saved" if cfg.resolved_anthropic_api_key() else "Not set",
    })
    results.append({
        "id": "openai_api",
        "label": "OpenAI API key",
        "ready": bool(cfg.resolved_openai_api_key()),
        "detail": "Key saved" if cfg.resolved_openai_api_key() else "Not set",
    })
    results.append({
        "id": "nvidia_nim",
        "label": "NVIDIA NIM API key",
        "ready": bool(cfg.resolved_nvidia_api_key()),
        "detail": "Key saved" if cfg.resolved_nvidia_api_key() else "Not set",
    })

    ollama_models: list[str] = []
    try:
        r = httpx.get(f"{cfg.ollama_url.rstrip('/')}/api/tags", timeout=1.5)
        if r.status_code == 200:
            ollama_models = [m["name"] for m in r.json().get("models", []) if "name" in m]
    except Exception:
        pass
    results.append({
        "id": "ollama",
        "label": "Local Ollama",
        "ready": bool(ollama_models),
        "detail": (", ".join(ollama_models[:3]) if ollama_models else "Offline / no models"),
    })

    compat_ok = False
    try:
        r = httpx.get(f"{cfg.openai_compat_url.rstrip('/')}/models", timeout=1.5)
        compat_ok = r.status_code == 200
    except Exception:
        pass
    results.append({
        "id": "openai_compat",
        "label": "OpenAI-Compat / FCC",
        "ready": compat_ok,
        "detail": cfg.openai_compat_url if compat_ok else f"Not reachable ({cfg.openai_compat_url})",
    })
    return results


def check_permissions_summary() -> dict[str, str]:
    """Return non-blocking OS permission status strings for onboarding diagnostics."""
    if sys.platform == "darwin":
        from jarvis.ui_control import has_screen_capture_permission, is_accessibility_trusted
        from jarvis.voice import get_microphone_status

        return {
            "microphone": get_microphone_status(),
            "accessibility": "authorized" if is_accessibility_trusted(prompt=False) else "not_granted",
            "screen_recording": "authorized" if has_screen_capture_permission() else "not_granted",
        }
    return {
        "microphone": "os_managed",
        "accessibility": "os_managed",
        "screen_recording": "os_managed",
    }


def has_any_ready_provider(cfg: JarvisConfig) -> bool:
    return any(item["ready"] for item in detect_available_providers(cfg))


def launch_cli_login(provider_id: str) -> None:
    """Open a Terminal/cmd window to run the chosen CLI agent's login command."""
    cmd_map = {
        "antigravity": "agy login",
        "claude_code": "claude",
        "codex": "codex login",
    }
    shell_cmd = cmd_map.get(provider_id)
    if not shell_cmd:
        return
    if sys.platform == "darwin":
        subprocess.Popen(
            [
                "/usr/bin/osascript",
                "-e",
                f'tell application "Terminal" to do script "{shell_cmd}"',
                "-e",
                'tell application "Terminal" to activate',
            ]
        )
    elif sys.platform == "win32":
        subprocess.Popen(["cmd", "/c", "start", "cmd", "/k", shell_cmd])


def run_setup_wizard_cli(cfg: JarvisConfig) -> bool:
    """Interactive terminal setup wizard (`jarvis --setup`)."""
    print("\n=== J.A.R.V.I.S. First-Run Setup Wizard ===\n")
    detected = detect_available_providers(cfg)
    print("Detected providers:")
    for item in detected:
        badge = "READY" if item["ready"] else "  -  "
        print(f"  [{badge}] {item['label']}: {item['detail']}")

    print("\nChoose your primary AI brain:")
    for idx, (_pid, desc) in enumerate(PROVIDER_OPTIONS, start=1):
        print(f"  {idx:>2}. {desc}")

    raw = input(f"\nEnter number [1-{len(PROVIDER_OPTIONS)}] (Enter = keep '{cfg.llm_provider}'): ").strip()
    if raw.isdigit() and 1 <= int(raw) <= len(PROVIDER_OPTIONS):
        cfg.llm_provider = PROVIDER_OPTIONS[int(raw) - 1][0]

    pid = cfg.llm_provider
    if pid == "gemini_api":
        key = input("Paste your Google Gemini API key (Enter to keep current): ").strip()
        if key:
            cfg.gemini_api_key = key
        mod = input(f"Model [{cfg.gemini_api_model}]: ").strip()
        if mod:
            cfg.gemini_api_model = mod
    elif pid == "anthropic_api":
        key = input("Paste your Anthropic API key (Enter to keep current): ").strip()
        if key:
            cfg.anthropic_api_key = key
        mod = input(f"Model [{cfg.anthropic_api_model}]: ").strip()
        if mod:
            cfg.anthropic_api_model = mod
    elif pid == "openai_api":
        key = input("Paste your OpenAI API key (Enter to keep current): ").strip()
        if key:
            cfg.openai_api_key = key
        mod = input(f"Model [{cfg.openai_api_model}]: ").strip()
        if mod:
            cfg.openai_api_model = mod
    elif pid == "nvidia_nim":
        key = input("Paste your NVIDIA NIM API key (Enter to keep current): ").strip()
        if key:
            cfg.nvidia_api_key = key
        mod = input(f"Model [{cfg.nvidia_api_model}]: ").strip()
        if mod:
            cfg.nvidia_api_model = mod
    elif pid == "openai_compat":
        url = input(f"Base URL [{cfg.openai_compat_url}]: ").strip()
        if url:
            cfg.openai_compat_url = url
        key = input("API key if required (Enter to skip): ").strip()
        if key:
            cfg.openai_compat_api_key = key
        mod = input(f"Model [{cfg.fallback_model or cfg.model}]: ").strip()
        if mod:
            cfg.fallback_model = mod
    elif pid == "ollama":
        url = input(f"Ollama URL [{cfg.ollama_url}]: ").strip()
        if url:
            cfg.ollama_url = url
        mod = input(f"Model name [{cfg.model}]: ").strip()
        if mod:
            cfg.model = mod

    title = input(f"\nWhat should JARVIS call you? [{cfg.user_title}]: ").strip()
    if title:
        cfg.user_title = title

    uk_ans = input("Enable optional UK Legal Research tools (BAILII / legislation.gov.uk)? [y/N]: ").strip().lower()
    if uk_ans in ("y", "yes"):
        cfg.enable_uk_legal = True
    elif uk_ans in ("n", "no"):
        cfg.enable_uk_legal = False

    print("\nPermissions check:")
    for perm_name, status in check_permissions_summary().items():
        print(f"  - {perm_name}: {status}")

    cfg.setup_completed = True
    save_config(cfg)
    print(f"\nSaved! Secrets stored securely in OS Keychain/Credential Manager when available.")
    print(f"Primary brain: {cfg.llm_provider} | Config: {cfg.config_file}\n")
    return True


def run_setup_wizard_gui(cfg: JarvisConfig) -> bool:
    """Cross-platform Tkinter Setup Wizard for macOS and Windows desktop builds."""
    try:
        import tkinter as tk
        from tkinter import messagebox, ttk
    except ImportError:
        return run_setup_wizard_cli(cfg)

    saved = {"ok": False}
    root = tk.Tk()
    root.title("J.A.R.V.I.S. • Connect Your AI Brain")
    root.geometry("560x560")
    root.resizable(False, False)

    pad = {"padx": 14, "pady": 6}
    tk.Label(
        root,
        text="J.A.R.V.I.S. Setup Wizard",
        font=("Helvetica", 16, "bold"),
    ).pack(pady=(14, 2))
    tk.Label(
        root,
        text="Use your Antigravity / Claude Code / Codex subscription, your own API key, or local Ollama.",
        wraplength=520,
    ).pack(pady=(0, 10))

    detected_frame = ttk.LabelFrame(root, text="Detected on this computer")
    detected_frame.pack(fill="x", **pad)
    for item in detect_available_providers(cfg)[:6]:
        status = "● READY" if item["ready"] else "○ Not ready"
        tk.Label(
            detected_frame,
            text=f"{status}  {item['label']} — {item['detail'][:48]}",
            anchor="w",
        ).pack(fill="x", padx=8, pady=1)

    form = ttk.LabelFrame(root, text="Brain Configuration")
    form.pack(fill="x", **pad)

    tk.Label(form, text="Primary provider:").grid(row=0, column=0, sticky="w", padx=8, pady=5)
    provider_var = tk.StringVar(value=cfg.llm_provider)
    provider_ids = [p[0] for p in PROVIDER_OPTIONS]
    combo = ttk.Combobox(form, textvariable=provider_var, values=provider_ids, state="readonly", width=34)
    combo.grid(row=0, column=1, sticky="w", padx=8, pady=5)

    tk.Label(form, text="How should JARVIS address you?").grid(row=1, column=0, sticky="w", padx=8, pady=5)
    title_var = tk.StringVar(value=cfg.user_title)
    tk.Entry(form, textvariable=title_var, width=36).grid(row=1, column=1, sticky="w", padx=8, pady=5)

    tk.Label(form, text="API Key (optional, saved to Keychain):").grid(row=2, column=0, sticky="w", padx=8, pady=5)
    key_var = tk.StringVar(value="")
    tk.Entry(form, textvariable=key_var, show="*", width=36).grid(row=2, column=1, sticky="w", padx=8, pady=5)

    tk.Label(form, text="Custom URL / Ollama URL:").grid(row=3, column=0, sticky="w", padx=8, pady=5)
    url_var = tk.StringVar(value=cfg.openai_compat_url)
    tk.Entry(form, textvariable=url_var, width=36).grid(row=3, column=1, sticky="w", padx=8, pady=5)

    tk.Label(form, text="Model override (optional):").grid(row=4, column=0, sticky="w", padx=8, pady=5)
    model_var = tk.StringVar(value=cfg.fallback_model)
    tk.Entry(form, textvariable=model_var, width=36).grid(row=4, column=1, sticky="w", padx=8, pady=5)

    uk_var = tk.BooleanVar(value=cfg.enable_uk_legal)
    tk.Checkbutton(form, text="Enable optional UK Legal Research tools (BAILII / legislation.gov.uk)", variable=uk_var).grid(
        row=5, column=0, columnspan=2, sticky="w", padx=8, pady=6
    )

    login_row = tk.Frame(root)
    login_row.pack(fill="x", padx=14, pady=6)
    tk.Button(login_row, text="Sign in: Antigravity", command=lambda: launch_cli_login("antigravity")).pack(side="left", padx=4)
    tk.Button(login_row, text="Sign in: Claude Code", command=lambda: launch_cli_login("claude_code")).pack(side="left", padx=4)
    tk.Button(login_row, text="Sign in: Codex", command=lambda: launch_cli_login("codex")).pack(side="left", padx=4)

    def on_save() -> None:
        chosen = provider_var.get().strip() or "auto"
        cfg.llm_provider = chosen
        cfg.user_title = title_var.get().strip() or "sir"
        cfg.enable_uk_legal = bool(uk_var.get())
        entered_key = key_var.get().strip()
        entered_url = url_var.get().strip()
        entered_model = model_var.get().strip()

        if chosen == "gemini_api":
            if entered_key:
                cfg.gemini_api_key = entered_key
            if entered_model:
                cfg.gemini_api_model = entered_model
        elif chosen == "anthropic_api":
            if entered_key:
                cfg.anthropic_api_key = entered_key
            if entered_model:
                cfg.anthropic_api_model = entered_model
        elif chosen == "openai_api":
            if entered_key:
                cfg.openai_api_key = entered_key
            if entered_model:
                cfg.openai_api_model = entered_model
        elif chosen == "nvidia_nim":
            if entered_key:
                cfg.nvidia_api_key = entered_key
            if entered_model:
                cfg.nvidia_api_model = entered_model
        elif chosen == "openai_compat":
            if entered_url:
                cfg.openai_compat_url = entered_url
            if entered_key:
                cfg.openai_compat_api_key = entered_key
            if entered_model:
                cfg.fallback_model = entered_model
        elif chosen == "ollama":
            if entered_url and "11434" in entered_url:
                cfg.ollama_url = entered_url
            if entered_model:
                cfg.model = entered_model
        elif chosen == "claude_code" and entered_model:
            cfg.claude_model = entered_model
        elif chosen == "codex" and entered_model:
            cfg.codex_model = entered_model
        elif chosen == "antigravity" and entered_model:
            cfg.antigravity_model = entered_model

        cfg.setup_completed = True
        save_config(cfg)
        saved["ok"] = True
        messagebox.showinfo("J.A.R.V.I.S.", f"Saved! Active brain: {cfg.llm_provider}.", parent=root)
        root.destroy()

    btns = tk.Frame(root)
    btns.pack(pady=10)
    tk.Button(btns, text="Save & Launch", width=16, command=on_save).pack(side="left", padx=8)
    tk.Button(btns, text="Cancel", width=12, command=root.destroy).pack(side="left", padx=8)

    root.mainloop()
    return saved["ok"]
