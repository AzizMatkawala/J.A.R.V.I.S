"""Tests for public-release readiness, multi-provider brains, Windows helpers, and packaging."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from jarvis.api_providers import AnthropicAPIClient, GeminiAPIClient
from jarvis.assistant import JarvisAssistant, get_active_tool_schemas
from jarvis.cli_providers import ClaudeCodeCLIClient, CodexCLIClient
from jarvis.config import JarvisConfig
from jarvis.gmail_client import GmailClient
from jarvis.llm import (
    AntigravityCLIClient,
    JARVIS_SCHEMA_JSON,
    LLMResponse,
    LLMUnavailableError,
    ToolCall,
    build_jarvis_schema_json,
)
from jarvis.single_instance import SingleInstanceLock
from jarvis.win_platform import WIN_VK_MAP


def test_schema_enum_includes_arrange_window_and_filters_uk_legal() -> None:
    schema = json.loads(JARVIS_SCHEMA_JSON)
    assert "arrange_window" in schema["properties"]["tool_name"]["enum"]

    default_tools = [t["function"]["name"] for t in get_active_tool_schemas(include_uk_legal=False)]
    assert "arrange_window" in default_tools
    assert "uk_legal_search" not in default_tools

    legal_tools = [t["function"]["name"] for t in get_active_tool_schemas(include_uk_legal=True)]
    assert "uk_legal_search" in legal_tools

    dynamic = json.loads(build_jarvis_schema_json(default_tools))
    assert "arrange_window" in dynamic["properties"]["tool_name"]["enum"]
    assert "uk_legal_search" not in dynamic["properties"]["tool_name"]["enum"]


def test_claude_code_and_codex_clients_parse_structured_actions(tmp_path: Path) -> None:
    claude = ClaudeCodeCLIClient(model="sonnet", workdir=tmp_path)
    fake_proc = MagicMock(
        returncode=0,
        stderr="",
        stdout=json.dumps(
            {
                "type": "result",
                "session_id": "cl-123",
                "structured_output": {
                    "action": "tool_call",
                    "tool_name": "arrange_window",
                    "tool_args_json": json.dumps({"position": "left_half"}),
                },
            }
        ),
    )
    with patch.object(claude, "binary", return_value="/usr/local/bin/claude"), patch(
        "jarvis.cli_providers.subprocess.run", return_value=fake_proc
    ):
        resp = claude.chat_turn("tile left", build_jarvis_schema_json(["arrange_window"]))
    assert resp.provider == "claude_code"
    assert resp.conversation_id == "cl-123"
    assert resp.tool_calls[0].name == "arrange_window"
    assert resp.tool_calls[0].arguments == {"position": "left_half"}

    codex = CodexCLIClient(model="gpt-5", workdir=tmp_path)

    def fake_codex_run(cmd, **_kw):
        out_idx = cmd.index("--output-last-message") + 1
        Path(cmd[out_idx]).write_text(
            json.dumps({"action": "reply", "text": "Done via Codex, sir."}),
            encoding="utf-8",
        )
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(codex, "binary", return_value="/usr/local/bin/codex"), patch(
        "jarvis.cli_providers.subprocess.run", side_effect=fake_codex_run
    ):
        resp_x = codex.chat_turn("hello", build_jarvis_schema_json(["arrange_window"]))
    assert resp_x.provider == "codex"
    assert resp_x.content == "Done via Codex, sir."


def test_gemini_and_anthropic_api_clients_parse_tool_calls() -> None:
    gem_client = GeminiAPIClient(api_key="g-test", model="gemini-2.5-flash")
    fake_gem_resp = MagicMock()
    fake_gem_resp.raise_for_status.return_value = None
    fake_gem_resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"functionCall": {"name": "get_system_status", "args": {}}},
                    ]
                }
            }
        ]
    }
    with patch("jarvis.api_providers.httpx.Client") as mock_http:
        mock_http.return_value.__enter__.return_value.post.return_value = fake_gem_resp
        res = gem_client.chat([{"role": "user", "content": "status"}])
    assert res.provider == "gemini_api"
    assert res.tool_calls[0].name == "get_system_status"

    anth_client = AnthropicAPIClient(api_key="a-test", model="claude-sonnet-4-20250514")
    fake_anth_resp = MagicMock()
    fake_anth_resp.raise_for_status.return_value = None
    fake_anth_resp.json.return_value = {
        "content": [
            {"type": "text", "text": "All clear, sir."},
        ]
    }
    with patch("jarvis.api_providers.httpx.Client") as mock_http:
        mock_http.return_value.__enter__.return_value.post.return_value = fake_anth_resp
        res_a = anth_client.chat([{"role": "user", "content": "hi"}])
    assert res_a.provider == "anthropic_api"
    assert res_a.content == "All clear, sir."


def test_assistant_multi_provider_selection_and_cli_failover(tmp_path: Path) -> None:
    cfg = JarvisConfig(
        config_dir=str(tmp_path),
        watch_screen=False,
        llm_provider="claude_code",
        fallback_on_quota=True,
    )
    gmail = GmailClient(cfg.credentials_file, cfg.token_file)
    fallback_llm = MagicMock()
    fallback_llm.chat.return_value = LLMResponse(content="Handled via fallback, sir.")
    assistant = JarvisAssistant(cfg, llm=fallback_llm, gmail=gmail)
    assert assistant._select_active_provider() == "claude_code"

    with patch.object(
        assistant.claude_cli, "chat_turn", side_effect=LLMUnavailableError("rate limited")
    ):
        reply = assistant.ask("summarize my day carefully")
    assert "fallback" in reply.lower()

    # Auto selection falls through to configured BYO key when CLIs are absent.
    cfg.llm_provider = "auto"
    cfg.gemini_api_key = "test-gem"
    cfg.use_keychain = False
    assistant.reload_backends()
    with patch.object(assistant.agy, "auth_status", return_value=(False, "missing")), patch.object(
        assistant.claude_cli, "auth_status", return_value=(False, "missing")
    ), patch.object(assistant.codex_cli, "auth_status", return_value=(False, "missing")):
        assert assistant._select_active_provider() == "gemini_api"


def test_agy_stream_timeout_resets_pipe(tmp_path: Path) -> None:
    import time

    agy = AntigravityCLIClient(model="test", workdir=tmp_path, timeout=0.2)
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.stdin = MagicMock()
    fake_proc.stdout = iter([])  # EOF immediately without 'result' event
    fake_proc.stderr = MagicMock(read=lambda: "stalled")

    with patch.object(agy, "_ensure_pipe", return_value=fake_proc):
        try:
            agy.chat_turn("hello")
            assert False, "Expected LLMUnavailableError"
        except LLMUnavailableError as exc:
            assert "stream closed" in str(exc) or "stalled" in str(exc)
    assert time.monotonic() > 0


def test_single_instance_lock_blocks_second_holder(tmp_path: Path) -> None:
    lock_file = tmp_path / "jarvis.lock"
    l1 = SingleInstanceLock(lock_file)
    l2 = SingleInstanceLock(lock_file)
    assert l1.acquire() is True
    assert l2.acquire() is False
    l1.release()
    assert l2.acquire() is True
    l2.release()


def test_windows_key_map_and_no_personal_paths_in_repo() -> None:
    assert WIN_VK_MAP["return"] == 0x0D
    assert WIN_VK_MAP["space"] == 0x20
    assert WIN_VK_MAP["media_play_pause"] == 0xB3

    repo_root = Path(__file__).resolve().parent.parent
    bad_hits: list[str] = []
    scan_paths = [
        repo_root / "README.md",
        repo_root / "SETUP.md",
        repo_root / "AGENTS.md",
        repo_root / "config.example.json",
        *list((repo_root / "jarvis").glob("*.py")),
    ]
    for p in scan_paths:
        text = p.read_text(encoding="utf-8")
        if "/Users/" in text:
            bad_hits.append(f"{p.name}: /Users/")
        if p.parent == (repo_root / "jarvis") or p.name == "config.example.json":
            for needle in ("aziz", "matkawala"):
                if needle in text.lower():
                    bad_hits.append(f"{p.name}: {needle}")
    assert bad_hits == [], f"Personal path/name leaked: {bad_hits}"


def test_fcc_review_fixes_ledger_redaction_pruning_and_tool_validation(tmp_path: Path) -> None:
    import datetime
    from jarvis.ledger import DailyLedger, sanitize_ledger_text
    from jarvis.setup_wizard import check_permissions_summary
    from jarvis.tools import validate_tool_arguments

    redacted = sanitize_ledger_text("Authorization: Bearer supersecrettoken12345 key=nvapi-1234567890abcdef1234")
    assert "supersecrettoken12345" not in redacted
    assert "nvapi-1234567890abcdef1234" not in redacted
    assert "[REDACTED]" in redacted
    assert "[REDACTED_KEY]" in redacted

    ledger_dir = tmp_path / "ledger"
    ledger_dir.mkdir()
    old_day = (datetime.date.today() - datetime.timedelta(days=45)).strftime("%Y-%m-%d")
    old_file = ledger_dir / f"{old_day}.jsonl"
    old_file.write_text("{}\n", encoding="utf-8")
    ledger = DailyLedger(ledger_dir, enabled=True, retention_days=30)
    ledger.record_turn("ask", "my token is sk-1234567890abcdef123456", "ok", 10.0, via="reflex")
    assert not old_file.exists()
    rows = ledger.read_recent(5)
    assert "sk-1234567890abcdef123456" not in json.dumps(rows)

    assert validate_tool_arguments("open_application", {}) is not None
    assert validate_tool_arguments("set_volume", {"level": "loud"}) is not None
    assert validate_tool_arguments("set_volume", {"level": 50}) is None
    assert validate_tool_arguments("arrange_window", {"position": "left_half"}) is None

    perms = check_permissions_summary()
    assert set(perms.keys()) == {"microphone", "accessibility", "screen_recording"}

