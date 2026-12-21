"""Self-diagnostics CLI (`jarvis --doctor [--json]`) inspired by DeskDive."""

from __future__ import annotations

import json
import platform
import sys
from typing import Any

from jarvis.config import JarvisConfig
from jarvis.setup_wizard import check_permissions_summary, detect_available_providers


def run_doctor(cfg: JarvisConfig) -> dict[str, Any]:
    """Inspect runtime, permissions, providers, and optional extras without modifying state."""
    providers = detect_available_providers(cfg)
    perms = check_permissions_summary()

    extras: dict[str, bool] = {}
    for mod in ("edge_tts", "faster_whisper", "sounddevice", "playwright", "mcp", "keyring", "scrapling", "markdownify"):
        try:
            __import__(mod)
            extras[mod] = True
        except Exception:
            extras[mod] = False

    return {
        "os": platform.system(),
        "os_version": platform.release(),
        "arch": platform.machine(),
        "python": sys.version.split()[0],
        "config_file": str(cfg.config_file),
        "config_exists": cfg.config_file.exists(),
        "llm_provider": cfg.llm_provider,
        "execution_mode": getattr(cfg, "execution_mode", "full_auto"),
        "permissions": perms,
        "providers": providers,
        "ready_provider_count": sum(1 for p in providers if p["ready"]),
        "packages": extras,
    }


def format_doctor(report: dict[str, Any], as_json: bool = False) -> str:
    if as_json:
        return json.dumps(report, indent=2)
    lines = [
        f"J.A.R.V.I.S. Doctor — {report['os']} {report['os_version']} ({report['arch']}) · Python {report['python']}",
        f"Config: {report['config_file']} ({'found' if report['config_exists'] else 'default'})",
        f"Provider: {report['llm_provider']} | Execution mode: {report['execution_mode']}",
        "",
        "Permissions:",
    ]
    for k, v in report["permissions"].items():
        lines.append(f"  - {k}: {v}")
    lines.append("")
    lines.append("AI Backends:")
    for p in report["providers"]:
        mark = "OK" if p["ready"] else "--"
        lines.append(f"  [{mark}] {p['label']}: {p['detail']}")
    lines.append("")
    ok_pkgs = [k for k, v in report["packages"].items() if v]
    miss_pkgs = [k for k, v in report["packages"].items() if not v]
    lines.append(f"Packages OK: {', '.join(ok_pkgs) or 'none'}")
    if miss_pkgs:
        lines.append(f"Optional/missing: {', '.join(miss_pkgs)}")
    return "\n".join(lines)
