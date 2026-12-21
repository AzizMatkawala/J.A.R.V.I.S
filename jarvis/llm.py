"""LLM clients: Antigravity CLI (`agy`) plus local Ollama / OpenAI-compatible fallbacks."""

from __future__ import annotations

import base64
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

JARVIS_SCHEMA_JSON = json.dumps(
    {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["reply", "tool_call"],
            },
            "text": {
                "type": "string",
                "description": "Concise spoken JARVIS response when action is 'reply'.",
            },
            "tool_name": {
                "type": "string",
                "enum": [
                    "get_latest_emails",
                    "read_email",
                    "draft_email",
                    "get_system_status",
                    "open_application",
                    "quit_application",
                    "open_url",
                    "set_volume",
                    "get_clipboard",
                    "set_clipboard",
                    "toggle_dark_mode",
                    "sleep_display",
                    "trash_path",
                    "run_shell_command",
                    "press_key",
                    "type_text",
                    "scroll_screen",
                    "auto_scroll_reels",
                    "see_screen",
                    "point_at",
                    "highlight_box",
                    "clear_overlay",
                    "move_cursor",
                    "click_at",
                    "drag_mouse",
                    "draw_circle",
                    "draw_arrow",
                    "draw_note",
                    "draw_sketch",
                    "listen_to_mac_audio",
                    "save_memory",
                    "log_life_event",
                    "search_memory",
                    "list_memories",
                    "forget_memory",
                    "run_background_task",
                    "schedule_reminder",
                    "list_background_tasks",
                    "cancel_background_task",
                    "list_shortcuts",
                    "run_shortcut",
                    "control_media",
                    "list_ui_elements",
                    "click_ui_element",
                    "type_in_ui_element",
                    "calibrate_pointer",
                    "arrange_window",
                    "browser_navigate",
                    "browser_tabs",
                    "browser_snapshot",
                    "browser_click",
                    "browser_type",
                    "browser_select_option",
                    "browser_press_key",
                    "browser_scroll",
                    "browser_eval",
                    "browser_screenshot",
                    "browser_connect_cdp",
                    "list_mcp_servers",
                    "list_mcp_tools",
                    "call_mcp_tool",
                    "scrape_webpage",
                    "uk_legal_search",
                    "uk_legislation_read",
                    "uk_caselaw_read",
                    "bailii_lookup",
                    "apple_calendar_list",
                    "apple_calendar_create",
                    "apple_calendar_delete",
                    "apple_reminders_list",
                    "apple_reminders_create",
                    "apple_reminders_complete",
                ],
            },
            "tool_args_json": {
                "type": "string",
                "description": "JSON object string of tool arguments when action is 'tool_call'.",
            },
        },
        "required": ["action"],
    }
)


def build_jarvis_schema_json(tool_names: list[str] | None = None) -> str:
    """Build structured-output JSON schema synchronized with active JARVIS tools."""
    schema = json.loads(JARVIS_SCHEMA_JSON)
    if tool_names:
        schema["properties"]["tool_name"]["enum"] = sorted(set(tool_names))
    return json.dumps(schema)


@dataclass
class ToolCall:
    """Normalized tool invocation returned by an LLM backend."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    """Normalized assistant turn from Antigravity CLI, Ollama, or OpenAI-compat."""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    conversation_id: str | None = None


class LLMUnavailableError(RuntimeError):
    """Raised when the configured LLM backend is unavailable or unauthenticated."""


def find_agy_binary(explicit_path: str = "") -> str | None:
    """Locate the Antigravity CLI (`agy`) binary on macOS, Windows, or Linux."""
    if explicit_path:
        expanded = Path(explicit_path).expanduser()
        if expanded.is_file() and os.access(expanded, os.X_OK):
            return str(expanded)

    found = shutil.which("agy")
    if found:
        return found

    candidates = [
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ]
    if sys.platform == "win32":
        localappdata = os.environ.get("LOCALAPPDATA", "")
        for ext in (".exe", ".cmd", ".bat"):
            candidates.append(Path.home() / ".local" / "bin" / f"agy{ext}")
            if localappdata:
                candidates.append(Path(localappdata) / "Programs" / "agy" / f"agy{ext}")
    for candidate in candidates:
        if candidate.is_file() and (sys.platform == "win32" or os.access(candidate, os.X_OK)):
            return str(candidate)
    return None


def _subprocess_env() -> dict[str, str]:
    """Ensure LaunchAgent/app bundles still see ~/.local/bin and Homebrew on PATH."""
    env = os.environ.copy()
    extra_bins = [str(Path.home() / ".local" / "bin")]
    if sys.platform != "win32":
        extra_bins.extend(["/opt/homebrew/bin", "/usr/local/bin"])
    current = env.get("PATH", "/usr/bin:/bin" if sys.platform != "win32" else "")
    env["PATH"] = os.pathsep.join([*extra_bins, current]) if current else os.pathsep.join(extra_bins)
    return env


class AntigravityCLIClient:
    """Uses the user's Antigravity CLI (`agy`) account via a warm persistent stream-json pipe."""

    def __init__(
        self,
        model: str = "gemini-4-hydrogen-low",
        agy_path: str = "",
        workdir: Path | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.model = model
        self.agy_path = agy_path
        self.workdir = workdir or (Path.home() / ".jarvis")
        self.timeout = timeout
        self._pipe_lock = threading.Lock()
        self._pipe_proc: subprocess.Popen[str] | None = None
        self._pipe_key: tuple[Any, ...] | None = None
        self._pipe_conv_id: str | None = None
        self._schema_json: str | None = None

    def set_schema_tool_names(self, tool_names: list[str]) -> None:
        self._schema_json = build_jarvis_schema_json(tool_names)

    def binary(self) -> str | None:
        return find_agy_binary(self.agy_path)

    def reset_session(self) -> None:
        """Close the persistent `agy` stream-json process so the next turn starts fresh."""
        with self._pipe_lock:
            proc = self._pipe_proc
            self._pipe_proc = None
            self._pipe_key = None
            self._pipe_conv_id = None
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()

    def configured_mcp_servers(self) -> list[str]:
        """Return enabled MCP server names from Antigravity's mcp_config.json."""
        cfg_path = Path.home() / ".gemini" / "config" / "mcp_config.json"
        try:
            if not cfg_path.is_file():
                return []
            raw = json.loads(cfg_path.read_text(encoding="utf-8") or "{}")
        except (OSError, json.JSONDecodeError):
            return []
        servers = raw.get("mcpServers") or {}
        if not isinstance(servers, dict):
            return []
        return sorted(
            str(name)
            for name, spec in servers.items()
            if isinstance(spec, dict) and not spec.get("disabled", False)
        )

    def _build_allow_rules(
        self,
        allow_gmail_cli: bool,
        allow_screen_view: bool,
        mcp_servers: tuple[str, ...] = (),
    ) -> list[str]:
        allow_rules: list[str] = []
        if allow_screen_view:
            jarvis_glob = f"{self.workdir}/*"
            allow_rules.extend(
                [
                    f"read_file({jarvis_glob})",
                    f"view_file({jarvis_glob})",
                ]
            )
        if allow_gmail_cli:
            allow_rules.append("command(regex:.*gmail (readonly|mutate create-draft).*)")
        allow_rules.append("command(regex:.*jarvis-(cal|legal).*)")
        allow_rules.append("command(regex:.*scrapling (extract|fetch|get).*)")
        for server_name in mcp_servers:
            allow_rules.append(f"mcp({server_name}/*)")
        return allow_rules

    def _ensure_pipe(
        self,
        allow_gmail_cli: bool,
        allow_screen_view: bool,
        conversation_id: str | None,
    ) -> subprocess.Popen[str]:
        exe = self.binary()
        if not exe:
            raise LLMUnavailableError(
                "Antigravity CLI (agy) was not found. Install it from https://antigravity.google/cli/install.sh."
            )

        mcp_servers = tuple(self.configured_mcp_servers())
        desired_key = (self.model, allow_gmail_cli, allow_screen_view, mcp_servers)
        with self._pipe_lock:
            if (
                self._pipe_proc is not None
                and self._pipe_proc.poll() is None
                and self._pipe_key == desired_key
                and (conversation_id is None or conversation_id == self._pipe_conv_id)
            ):
                return self._pipe_proc

        # Configuration or conversation changed — spin up a fresh warm process.
        self.reset_session()
        self.workdir.mkdir(parents=True, exist_ok=True)
        cmd = [
            exe,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--json-schema",
            self._schema_json or JARVIS_SCHEMA_JSON,
        ]
        allow_rules = self._build_allow_rules(
            allow_gmail_cli,
            allow_screen_view,
            mcp_servers=mcp_servers,
        )
        if allow_rules:
            cmd.extend(
                ["--settings", json.dumps({"permissions": {"allow": allow_rules}})]
            )
        if self.model:
            cmd.extend(["--model", self.model])
        if conversation_id:
            cmd.extend(["--conversation", conversation_id])

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.workdir),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=_subprocess_env(),
            )
        except OSError as exc:
            raise LLMUnavailableError(f"Failed to launch agy: {exc}") from exc

        with self._pipe_lock:
            self._pipe_proc = proc
            self._pipe_key = desired_key
            self._pipe_conv_id = conversation_id
        return proc

    def auth_status(self) -> tuple[bool, str]:
        """Return (is_authenticated, status_detail) via `agy login --status`."""
        exe = self.binary()
        if not exe:
            return False, "Antigravity CLI (agy) not installed"
        try:
            proc = subprocess.run(
                [exe, "login", "--status"],
                capture_output=True,
                text=True,
                timeout=8,
                env=_subprocess_env(),
            )
            detail = (proc.stdout or proc.stderr or "").strip()
            return proc.returncode == 0, detail
        except Exception as exc:
            return False, str(exc)

    def has_gmail_plugin(self) -> bool:
        """Return True if the Antigravity Gmail plugin skill is installed."""
        plugin_skill = Path.home() / ".gemini" / "config" / "plugins" / "gmail" / "skills" / "gmail" / "SKILL.md"
        return plugin_skill.is_file()

    def status_summary(self) -> str:
        exe = self.binary()
        if not exe:
            return "Antigravity: CLI (agy) missing"
        ok, detail = self.auth_status()
        if not ok:
            return "Antigravity: Sign in required (`agy login`)"
        model_label = self.model or "default"
        if "Signed in as " in detail:
            acct = detail.replace("Signed in as ", "").split(" (")[0].strip()
            return f"Antigravity ({model_label}): {acct}"
        return f"Antigravity ({model_label}): Ready"

    def chat_turn(
        self,
        prompt: str,
        conversation_id: str | None = None,
        allow_gmail_cli: bool = False,
        allow_screen_view: bool = True,
    ) -> LLMResponse:
        """Execute one turn over the persistent warm `agy` stream-json session."""
        proc = self._ensure_pipe(allow_gmail_cli, allow_screen_view, conversation_id)
        assert proc.stdin is not None and proc.stdout is not None

        payload = json.dumps({"event": "user", "message": {"content": prompt}})
        try:
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()
        except OSError as exc:
            self.reset_session()
            raise LLMUnavailableError(f"Antigravity pipe write failed: {exc}") from exc

        data: dict[str, Any] | None = None
        line_q: queue.Queue[str | None] = queue.Queue()

        def _drain_stdout() -> None:
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    line_q.put(raw_line)
            finally:
                line_q.put(None)

        reader = threading.Thread(target=_drain_stdout, daemon=True)
        reader.start()
        deadline = threading.Event()
        import time as _time

        end_time = _time.monotonic() + max(5.0, float(self.timeout))
        while not deadline.is_set():
            remaining = end_time - _time.monotonic()
            if remaining <= 0:
                self.reset_session()
                raise LLMUnavailableError(f"Antigravity timed out after {int(self.timeout)}s.")
            try:
                line = line_q.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            if line is None:
                break
            stripped = line.strip()
            if not stripped:
                continue
            try:
                ev = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if ev.get("event") == "init":
                cid = ev.get("conversation_id")
                if cid:
                    with self._pipe_lock:
                        self._pipe_conv_id = cid
            elif ev.get("event") == "result":
                res = ev.get("result")
                if isinstance(res, dict):
                    data = res
                break

        if data is None:
            stderr_txt = ""
            if proc.poll() is not None and proc.stderr is not None:
                stderr_txt = proc.stderr.read().strip()
            self.reset_session()
            raise LLMUnavailableError(stderr_txt or "Antigravity stream closed without a result.")

        if data.get("status") not in (None, "SUCCESS"):
            err = data.get("error") or data.get("status")
            raise LLMUnavailableError(f"Antigravity returned {err}")

        new_conv_id = data.get("conversation_id") or conversation_id
        with self._pipe_lock:
            self._pipe_conv_id = new_conv_id

        structured = data.get("structured_output")
        if not isinstance(structured, dict):
            structured = _try_parse_dict(data.get("response", ""))

        if isinstance(structured, dict):
            action = structured.get("action")
            if action == "tool_call" and structured.get("tool_name"):
                raw_args = structured.get("tool_args_json") or "{}"
                return LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="agy_tool_0",
                            name=str(structured["tool_name"]),
                            arguments=_parse_args(raw_args),
                        )
                    ],
                    provider="antigravity",
                    model=self.model or "default",
                    conversation_id=new_conv_id,
                )

            text = str(structured.get("text") or "").strip()
            if text:
                return LLMResponse(
                    content=text,
                    provider="antigravity",
                    model=self.model or "default",
                    conversation_id=new_conv_id,
                )

        return LLMResponse(
            content=str(data.get("response") or "").strip(),
            provider="antigravity",
            model=self.model or "default",
            conversation_id=new_conv_id,
        )


class LocalLLMClient:
    """Unified client for local Ollama and OpenAI-compatible chat/proxy endpoints (including FCC)."""

    def __init__(
        self,
        provider: str = "auto",
        ollama_url: str = "http://127.0.0.1:11434",
        openai_compat_url: str = "http://127.0.0.1:8082/v1",
        openai_compat_api_key: str = "",
        model: str = "qwen3.5:2b",
        timeout: float = 60.0,
    ) -> None:
        self.provider = provider
        self.ollama_url = ollama_url.rstrip("/")
        self.openai_compat_url = openai_compat_url.rstrip("/")
        self.openai_compat_api_key = openai_compat_api_key.strip()
        self.model = model
        self.timeout = timeout

    def _openai_headers(self) -> dict[str, str]:
        if self.openai_compat_api_key:
            return {"Authorization": f"Bearer {self.openai_compat_api_key}"}
        return {}

    def detect_backend(self) -> tuple[str, str]:
        """Return (provider_name, resolved_model) for the first reachable local/proxy LLM."""
        checks = []
        if self.provider in ("auto", "openai_compat"):
            checks.append(("openai_compat", self._probe_openai_compat))
        if self.provider in ("auto", "ollama"):
            checks.append(("ollama", self._probe_ollama))

        for name, probe in checks:
            models = probe()
            if models is not None:
                chosen = self._pick_model(models, backend=name)
                return name, chosen

        raise LLMUnavailableError(
            f"No local or FCC fallback LLM server responded at {self.openai_compat_url} or {self.ollama_url}."
        )

    def status_summary(self) -> str:
        """Short human-readable backend status for the menu bar."""
        try:
            backend, chosen = self.detect_backend()
            if backend == "ollama":
                return f"Ollama: {chosen}"
            label = "FCC" if ":8082" in self.openai_compat_url else "OpenAI-Compat"
            return f"{label}: {chosen}"
        except LLMUnavailableError:
            return "Fallback LLM Offline"

    def _pick_model(self, available: list[str], backend: str = "ollama") -> str:
        if not available:
            return self.model
        if self.model in available:
            return self.model
        for candidate in available:
            if self.model and (candidate.startswith(self.model) or self.model.startswith(candidate)):
                return candidate
        # For FCC / OpenAI-compatible proxies, prefer standard route alias over local Ollama tag.
        if backend == "openai_compat":
            for preferred in ("claude-sonnet-5-5", "default"):
                if preferred in available:
                    return preferred
        return available[0]

    def _probe_ollama(self) -> list[str] | None:
        try:
            with httpx.Client(timeout=2.0) as client:
                resp = client.get(f"{self.ollama_url}/api/tags")
                if resp.status_code != 200:
                    return None
                data = resp.json()
                return [m["name"] for m in data.get("models", []) if "name" in m]
        except httpx.HTTPError:
            return None

    def _probe_openai_compat(self) -> list[str] | None:
        try:
            with httpx.Client(timeout=2.0, headers=self._openai_headers()) as client:
                resp = client.get(f"{self.openai_compat_url}/models")
                if resp.status_code != 200:
                    return None
                data = resp.json()
                return [m["id"] for m in data.get("data", []) if "id" in m]
        except httpx.HTTPError:
            return None

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        image_path: Path | None = None,
    ) -> LLMResponse:
        """Send a chat completion request to the active local or proxy backend."""
        backend, chosen_model = self.detect_backend()
        if backend == "ollama":
            return self._chat_ollama(chosen_model, messages, tools)
        return self._chat_openai_compat(chosen_model, messages, tools, image_path=image_path)

    def _chat_ollama(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        ollama_messages = _normalize_messages_for_ollama(messages)
        payload: dict[str, Any] = {
            "model": model,
            "messages": ollama_messages,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(f"{self.ollama_url}/api/chat", json=payload)
                if resp.status_code == 400 and tools:
                    logger.info("Model %s rejected tools schema; retrying plain chat.", model)
                    payload.pop("tools", None)
                    resp = client.post(f"{self.ollama_url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(_extract_http_error(exc)) from exc

        msg = data.get("message", {})
        parsed_calls: list[ToolCall] = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            raw_args = fn.get("arguments", {})
            parsed_calls.append(
                ToolCall(
                    id=tc.get("id") or f"call_{idx}",
                    name=fn.get("name", ""),
                    arguments=_parse_args(raw_args),
                )
            )

        return LLMResponse(
            content=(msg.get("content") or "").strip(),
            tool_calls=parsed_calls,
            provider="ollama",
            model=model,
        )

    def _chat_openai_compat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        image_path: Path | None = None,
    ) -> LLMResponse:
        msg_payload = _attach_image_to_last_user_message(messages, image_path)
        payload: dict[str, Any] = {
            "model": model,
            "messages": msg_payload,
            "temperature": 0.4,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            with httpx.Client(timeout=self.timeout, headers=self._openai_headers()) as client:
                resp = client.post(f"{self.openai_compat_url}/chat/completions", json=payload)
                if resp.status_code in (400, 422) and image_path is not None:
                    # Retry without multimodal image block if the active model is text-only.
                    payload["messages"] = messages
                    resp = client.post(f"{self.openai_compat_url}/chat/completions", json=payload)
                if resp.status_code in (400, 422) and tools:
                    payload.pop("tools", None)
                    payload.pop("tool_choice", None)
                    resp = client.post(f"{self.openai_compat_url}/chat/completions", json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(_extract_http_error(exc)) from exc

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message", {})
        parsed_calls: list[ToolCall] = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            parsed_calls.append(
                ToolCall(
                    id=tc.get("id") or f"call_{idx}",
                    name=fn.get("name", ""),
                    arguments=_parse_args(fn.get("arguments", {})),
                )
            )

        return LLMResponse(
            content=(msg.get("content") or "").strip(),
            tool_calls=parsed_calls,
            provider="openai_compat",
            model=model,
        )


def _parse_agy_json(stdout: str) -> dict[str, Any] | None:
    """Extract the JSON envelope printed by `agy --output-format json`."""
    if not stdout:
        return None
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                loaded = json.loads(line)
                if isinstance(loaded, dict):
                    return loaded
            except json.JSONDecodeError:
                continue
    return None


def _try_parse_dict(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    for line in reversed(raw.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                loaded = json.loads(line)
                if isinstance(loaded, dict):
                    return loaded
            except json.JSONDecodeError:
                continue
    return None


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _extract_http_error(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        resp = exc.response
        try:
            body = resp.json()
            err_obj = body.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                return f"Fallback HTTP {resp.status_code}: {err_obj['message']}"
            if body.get("detail"):
                return f"Fallback HTTP {resp.status_code}: {body['detail']}"
        except Exception:
            pass
        return f"Fallback HTTP {resp.status_code}: {resp.text[:240]}"
    return f"Fallback connection failed: {exc}"


def _attach_image_to_last_user_message(
    messages: list[dict[str, Any]],
    image_path: Path | None,
) -> list[dict[str, Any]]:
    if image_path is None or not image_path.is_file():
        return messages
    try:
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    except OSError:
        return messages

    copied = [dict(m) for m in messages]
    for idx in range(len(copied) - 1, -1, -1):
        if copied[idx].get("role") == "user" and isinstance(copied[idx].get("content"), str):
            text = copied[idx]["content"]
            copied[idx]["content"] = [
                {"type": "text", "text": text},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                },
            ]
            break
    return copied


def _normalize_messages_for_ollama(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure assistant tool_calls arguments are dicts as Ollama /api/chat expects."""
    normalized: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            copy_msg = dict(msg)
            fixed_calls = []
            for tc in msg["tool_calls"]:
                fn = dict(tc.get("function", {}))
                fn["arguments"] = _parse_args(fn.get("arguments", {}))
                fixed_calls.append({"type": "function", "function": fn})
            copy_msg["tool_calls"] = fixed_calls
            normalized.append(copy_msg)
        else:
            normalized.append(msg)
    return normalized
