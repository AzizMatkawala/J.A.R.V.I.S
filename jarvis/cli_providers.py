"""Shared-subscription CLI LLM backends: Claude Code (`claude`) and OpenAI Codex (`codex`)."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from jarvis.llm import (
    LLMResponse,
    LLMUnavailableError,
    ToolCall,
    _parse_args,
    _subprocess_env,
    _try_parse_dict,
)

logger = logging.getLogger(__name__)


def find_cli_binary(name: str, explicit_path: str = "") -> str | None:
    """Locate a CLI binary on macOS, Windows, or Linux even inside GUI app bundles."""
    if explicit_path:
        expanded = Path(explicit_path).expanduser()
        if expanded.is_file() and os.access(expanded, os.X_OK):
            return str(expanded)

    found = shutil.which(name)
    if found:
        return found

    candidates: list[Path] = [
        Path.home() / ".local" / "bin" / name,
        Path.home() / ".npm-global" / "bin" / name,
        Path("/opt/homebrew/bin") / name,
        Path("/usr/local/bin") / name,
    ]
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        for ext in (".exe", ".cmd", ".bat"):
            if appdata:
                candidates.append(Path(appdata) / "npm" / f"{name}{ext}")
            if localappdata:
                candidates.append(Path(localappdata) / "Programs" / name / f"{name}{ext}")
                candidates.append(Path(localappdata) / "Microsoft" / "WinGet" / "Links" / f"{name}{ext}")
            candidates.append(Path.home() / ".local" / "bin" / f"{name}{ext}")

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _extract_structured_action(
    raw_json_or_text: str,
    provider: str,
    model: str,
    conversation_id: str | None = None,
) -> LLMResponse:
    parsed = _try_parse_dict(raw_json_or_text)
    if isinstance(parsed, dict):
        # Unwrap Claude Code `--output-format json` envelope if present.
        if isinstance(parsed.get("structured_output"), dict):
            parsed = parsed["structured_output"]
        elif isinstance(parsed.get("result"), str) and parsed.get("type") == "result":
            inner = _try_parse_dict(parsed["result"])
            if isinstance(inner, dict):
                parsed = inner
            else:
                return LLMResponse(
                    content=parsed["result"].strip(),
                    provider=provider,
                    model=model,
                    conversation_id=conversation_id,
                )

        if parsed.get("action") == "tool_call" and parsed.get("tool_name"):
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id=f"{provider}_tool_0",
                        name=str(parsed["tool_name"]),
                        arguments=_parse_args(parsed.get("tool_args_json", "{}")),
                    )
                ],
                provider=provider,
                model=model,
                conversation_id=conversation_id,
            )
        text = str(parsed.get("text") or "").strip()
        if text:
            return LLMResponse(
                content=text,
                provider=provider,
                model=model,
                conversation_id=conversation_id,
            )
    return LLMResponse(
        content=(raw_json_or_text or "").strip(),
        provider=provider,
        model=model,
        conversation_id=conversation_id,
    )


class ClaudeCodeCLIClient:
    """Uses the user's Claude Code CLI (`claude`) subscription via non-interactive JSON output."""

    def __init__(
        self,
        model: str = "",
        claude_path: str = "",
        workdir: Path | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.model = model.strip()
        self.claude_path = claude_path.strip()
        self.workdir = workdir or (Path.home() / ".jarvis")
        self.timeout = timeout

    def binary(self) -> str | None:
        return find_cli_binary("claude", self.claude_path)

    def reset_session(self) -> None:
        return None

    def auth_status(self) -> tuple[bool, str]:
        exe = self.binary()
        if not exe:
            return False, "Claude Code CLI (`claude`) not installed"
        # Check presence of Claude auth config/status safely without burning tokens.
        for marker in (
            Path.home() / ".claude.json",
            Path.home() / ".claude" / ".credentials.json",
            Path.home() / ".config" / "claude" / "credentials.json",
        ):
            if marker.is_file():
                return True, f"Claude Code installed ({exe})"
        if os.environ.get("ANTHROPIC_API_KEY"):
            return True, "Claude Code ready via ANTHROPIC_API_KEY"
        try:
            proc = subprocess.run(
                [exe, "--version"],
                capture_output=True,
                text=True,
                timeout=6,
                env=_subprocess_env(),
            )
            if proc.returncode == 0:
                return True, f"Claude Code {(proc.stdout or '').strip()}"
        except Exception as exc:
            return False, str(exc)
        return False, "Sign in with `claude` in Terminal"

    def status_summary(self) -> str:
        exe = self.binary()
        if not exe:
            return "Claude Code: CLI missing"
        ok, _ = self.auth_status()
        if not ok:
            return "Claude Code: Sign in required"
        return f"Claude Code ({self.model or 'default'}): Ready"

    def chat_turn(
        self,
        prompt: str,
        schema_json: str,
        conversation_id: str | None = None,
    ) -> LLMResponse:
        exe = self.binary()
        if not exe:
            raise LLMUnavailableError(
                "Claude Code CLI (`claude`) was not found. Install it via https://docs.anthropic.com/en/docs/claude-code."
            )
        self.workdir.mkdir(parents=True, exist_ok=True)
        cmd = [
            exe,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--json-schema",
            schema_json,
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        if conversation_id:
            cmd.extend(["--resume", conversation_id])

        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.workdir),
                capture_output=True,
                text=True,
                timeout=self.timeout,
                env=_subprocess_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise LLMUnavailableError(f"Claude Code timed out after {int(self.timeout)}s.") from exc
        except OSError as exc:
            raise LLMUnavailableError(f"Failed to launch Claude Code: {exc}") from exc

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise LLMUnavailableError(f"Claude Code failed: {err[:280]}")

        raw_out = (proc.stdout or "").strip()
        new_cid = conversation_id
        outer = _try_parse_dict(raw_out)
        if isinstance(outer, dict):
            if outer.get("session_id"):
                new_cid = str(outer["session_id"])
            if outer.get("is_error"):
                raise LLMUnavailableError(f"Claude Code error: {str(outer.get('result', ''))[:240]}")

        return _extract_structured_action(
            raw_out,
            provider="claude_code",
            model=self.model or "default",
            conversation_id=new_cid,
        )


class CodexCLIClient:
    """Uses the user's OpenAI Codex CLI (`codex`) subscription via `codex exec`."""

    def __init__(
        self,
        model: str = "",
        codex_path: str = "",
        workdir: Path | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.model = model.strip()
        self.codex_path = codex_path.strip()
        self.workdir = workdir or (Path.home() / ".jarvis")
        self.timeout = timeout

    def binary(self) -> str | None:
        return find_cli_binary("codex", self.codex_path)

    def reset_session(self) -> None:
        return None

    def auth_status(self) -> tuple[bool, str]:
        exe = self.binary()
        if not exe:
            return False, "OpenAI Codex CLI (`codex`) not installed"
        if (Path.home() / ".codex" / "auth.json").is_file():
            return True, f"Codex authenticated ({exe})"
        if os.environ.get("OPENAI_API_KEY"):
            return True, "Codex ready via OPENAI_API_KEY"
        try:
            proc = subprocess.run(
                [exe, "--version"],
                capture_output=True,
                text=True,
                timeout=6,
                env=_subprocess_env(),
            )
            if proc.returncode == 0:
                return True, f"Codex {(proc.stdout or '').strip()} (run `codex login` if prompted)"
        except Exception as exc:
            return False, str(exc)
        return False, "Sign in with `codex login`"

    def status_summary(self) -> str:
        exe = self.binary()
        if not exe:
            return "Codex: CLI missing"
        ok, _ = self.auth_status()
        if not ok:
            return "Codex: Sign in required"
        return f"Codex ({self.model or 'default'}): Ready"

    def chat_turn(
        self,
        prompt: str,
        schema_json: str,
        conversation_id: str | None = None,
    ) -> LLMResponse:
        exe = self.binary()
        if not exe:
            raise LLMUnavailableError(
                "OpenAI Codex CLI (`codex`) was not found. Install it with `npm i -g @openai/codex`."
            )
        self.workdir.mkdir(parents=True, exist_ok=True)
        out_file = self.workdir / ".codex_last_msg.txt"
        schema_file = self.workdir / ".jarvis_schema.json"
        try:
            schema_file.write_text(schema_json, encoding="utf-8")
        except OSError:
            pass

        cmd = [
            exe,
            "exec",
            "--skip-git-repo-check",
            "--output-last-message",
            str(out_file),
            "--output-schema",
            str(schema_file),
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        cmd.append(prompt)

        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.workdir),
                capture_output=True,
                text=True,
                timeout=self.timeout,
                env=_subprocess_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise LLMUnavailableError(f"Codex timed out after {int(self.timeout)}s.") from exc
        except OSError as exc:
            raise LLMUnavailableError(f"Failed to launch Codex: {exc}") from exc

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise LLMUnavailableError(f"Codex failed: {err[:280]}")

        raw_msg = ""
        if out_file.is_file():
            try:
                raw_msg = out_file.read_text(encoding="utf-8").strip()
            except OSError:
                raw_msg = ""
        if not raw_msg:
            raw_msg = (proc.stdout or "").strip()

        return _extract_structured_action(
            raw_msg,
            provider="codex",
            model=self.model or "default",
            conversation_id=conversation_id,
        )
