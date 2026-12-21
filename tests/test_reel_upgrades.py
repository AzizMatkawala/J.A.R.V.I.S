"""Tests for reel-inspired upgrades: workflows, doctor, MCP server, execution modes, numbered controls, and multilingual/contextual reflexes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from jarvis.config import JarvisConfig
from jarvis.doctor import format_doctor, run_doctor
from jarvis.gmail_client import GmailClient
from jarvis.lanes import classify_tool_lane
from jarvis.llm import build_jarvis_schema_json
from jarvis.mcp_server import create_jarvis_mcp_server
from jarvis.overlay import SkydiveOverlay
from jarvis.reflexes import execute_reflex, match_reflex, record_scroll_context
from jarvis.tools import TOOL_SCHEMAS, ToolExecutor, validate_tool_arguments
from jarvis.workflows import WorkflowStore


def _make_executor(tmp_path: Path, **kwargs) -> ToolExecutor:
    gmail = GmailClient(tmp_path / "creds.json", tmp_path / "token.json")
    return ToolExecutor(gmail=gmail, config_dir=tmp_path, **kwargs)


def test_workflow_store_save_list_run_abort_delete(tmp_path: Path) -> None:
    store = WorkflowStore(tmp_path / "workflows.json")
    saved = store.save_workflow(
        "Morning Routine",
        [
            {"tool": "list_workflows", "args": {}},
            {"tool": "get_system_status", "args": {}},
        ],
    )
    assert saved["status"] == "saved"
    assert saved["id"] == "morning_routine"
    assert saved["step_count"] == 2

    items = store.list_workflows()
    assert len(items) == 1
    assert items[0]["name"] == "Morning Routine"

    ex = _make_executor(tmp_path, workflows=store)
    ran = store.run_workflow("morning", ex)
    assert ran["status"] == "completed"
    assert ran["step_count"] == 2

    # Abort stops workflow cleanly
    ex.abort_event.set()
    aborted = store.run_workflow("morning_routine", ex)
    assert aborted["status"] == "aborted"
    assert aborted["completed_steps"] == 0

    deleted = store.delete_workflow("Morning Routine")
    assert deleted["status"] == "deleted"
    assert store.list_workflows() == []


def test_execution_modes_read_only_ask_first_and_full_auto(tmp_path: Path) -> None:
    # read_only blocks mutating tools but allows observe / list_workflows
    ex_ro = _make_executor(tmp_path, execution_mode="read_only")
    blocked = json.loads(ex_ro.run("click_at", {"x": 100, "y": 100}))
    assert blocked.get("read_only") is True
    assert "read_only" in blocked.get("error", "")

    allowed = json.loads(ex_ro.run("list_workflows", {}))
    assert "error" not in allowed

    # ask_first without callback returns needs_confirmation
    ex_ask = _make_executor(tmp_path, execution_mode="ask_first")
    needs = json.loads(ex_ask.run("run_shell_command", {"command": "echo hi"}))
    assert needs.get("needs_confirmation") is True

    # ask_first with declining callback rejects
    calls: list[tuple[str, dict]] = []

    def deny(name: str, args: dict) -> bool:
        calls.append((name, args))
        return False

    ex_ask.confirm_callback = deny
    declined = json.loads(ex_ask.run("run_shell_command", {"command": "echo hi"}))
    assert declined.get("declined") is True
    assert calls[0][0] == "run_shell_command"

    # ask_first with approving callback proceeds
    ex_ask.confirm_callback = lambda _n, _a: True
    ok = json.loads(ex_ask.run("run_shell_command", {"command": "echo jarvis_ok"}))
    assert ok.get("returncode") == 0
    assert "jarvis_ok" in ok.get("stdout", "")


def test_show_numbers_click_number_hide_numbers_and_overlay(tmp_path: Path) -> None:
    overlay = SkydiveOverlay()
    overlay._redraw = MagicMock()  # avoid AppKit main thread in unit tests
    ex = _make_executor(tmp_path, overlay=overlay)

    fake_ui = {
        "app": "Safari",
        "window": "Example",
        "elements": [
            {"role": "AXButton", "label": "Back", "center_x": 40, "center_y": 50, "w": 24, "h": 24},
            {"role": "AXButton", "label": "Reload", "center_x": 88, "center_y": 50, "w": 24, "h": 24},
        ],
    }
    with patch("jarvis.tools.get_frontmost_ui_elements", return_value=fake_ui):
        res = json.loads(ex.run("show_numbers", {"max_elements": 10}))
    assert res["status"] == "numbered"
    assert res["count"] == 2
    assert len(overlay._state.number_badges) == 2

    with patch.object(ex, "_require_accessibility", return_value=None), patch(
        "jarvis.tools.click_at", return_value={"status": "clicked", "x": 88, "y": 50}
    ) as mock_click:
        clicked = json.loads(ex.run("click_number", {"number": 2}))
    assert clicked["number"] == 2
    assert clicked["label"] == "Reload"
    assert mock_click.call_args[0][0] == 88.0
    assert mock_click.call_args[0][1] == 50.0
    assert overlay._state.number_badges == []

    # Invalid number errors cleanly
    missing = json.loads(ex.run("click_number", {"number": 99}))
    assert "error" in missing

    # hide_numbers clears map and overlay
    overlay.show_number_badges([{"number": 1, "x": 10, "y": 10}], auto_clear_seconds=0)
    hidden = json.loads(ex.run("hide_numbers", {}))
    assert hidden["status"] == "cleared"
    assert overlay._state.number_badges == []


def test_lanes_and_schemas_include_new_tools() -> None:
    assert classify_tool_lane("show_numbers") == "screen"
    assert classify_tool_lane("click_number") == "screen"
    assert classify_tool_lane("hide_numbers") == "screen"
    assert classify_tool_lane("save_workflow") == "background"
    assert classify_tool_lane("list_workflows") == "background"

    names = [item["function"]["name"] for item in TOOL_SCHEMAS]
    for expected in (
        "show_numbers",
        "click_number",
        "hide_numbers",
        "save_workflow",
        "run_workflow",
        "list_workflows",
        "delete_workflow",
    ):
        assert expected in names

    assert validate_tool_arguments("click_number", {}) is not None
    assert validate_tool_arguments("click_number", {"number": 3}) is None
    assert validate_tool_arguments("save_workflow", {"name": "x", "steps": "bad"}) is not None

    schema = json.loads(build_jarvis_schema_json(names))
    assert "show_numbers" in schema["properties"]["tool_name"]["enum"]
    assert "run_workflow" in schema["properties"]["tool_name"]["enum"]


def test_contextual_scroll_and_multilingual_reflexes(tmp_path: Path) -> None:
    # Contextual scroll follow-ups
    record_scroll_context("down")
    more = match_reflex("a little more")
    assert more is not None and more.tool_name == "scroll_screen" and more.arguments["direction"] == "down"

    back = match_reflex("scroll back")
    assert back is not None and back.tool_name == "scroll_screen" and back.arguments["direction"] == "up"

    # Numbered controls & workflow reflexes
    m_show = match_reflex("show numbers")
    assert m_show is not None and m_show.tool_name == "show_numbers"

    m_click = match_reflex("click 3")
    assert m_click is not None and m_click.tool_name == "click_number" and m_click.arguments["number"] == 3

    m_wf = match_reflex("run workflow morning")
    assert m_wf is not None and m_wf.tool_name == "run_workflow" and m_wf.arguments["name"] == "morning"

    # Multilingual instant reflexes
    for phrase, expected_tool in (
        ("neeche scroll karo", "scroll_screen"),
        ("Desplázate hacia abajo", "scroll_screen"),
        ("向上滚动", "scroll_screen"),
        ("gaana roko", "control_media"),
        ("agla gaana", "control_media"),
    ):
        m = match_reflex(phrase)
        assert m is not None, f"Expected reflex for {phrase!r}"
        assert m.tool_name == expected_tool

    # Reply formatting for show_numbers
    ex = _make_executor(tmp_path)
    with patch.object(ex, "run", return_value=json.dumps({"status": "numbered", "count": 5})):
        handled, reply = execute_reflex(m_show, ex, user_title="sir")
    assert handled is True
    assert "5" in reply


def test_doctor_and_mcp_server_registration(tmp_path: Path) -> None:
    cfg = JarvisConfig(config_dir=str(tmp_path))
    with patch("jarvis.doctor.detect_available_providers", return_value=[
        {"id": "ollama", "label": "Ollama", "ready": False, "detail": "not running"}
    ]), patch("jarvis.doctor.check_permissions_summary", return_value={"microphone": "authorized"}):
        report = run_doctor(cfg)
    assert report["execution_mode"] == "full_auto"
    assert "packages" in report
    parsed_json = json.loads(format_doctor(report, as_json=True))
    assert parsed_json["os"] == report["os"]
    human = format_doctor(report, as_json=False)
    assert "J.A.R.V.I.S. Doctor" in human

    mcp = create_jarvis_mcp_server(cfg)
    assert mcp is not None
    # Verify core tools are registered on MCPServer
    tool_mgr = getattr(mcp, "_tool_manager", None)
    if tool_mgr is not None and hasattr(tool_mgr, "_tools"):
        tool_names = set(tool_mgr._tools.keys())
        for expected in (
            "desktop_observe",
            "desktop_click",
            "desktop_click_element",
            "desktop_type",
            "desktop_scroll",
            "desktop_arrange_window",
            "overlay_show_numbers",
            "overlay_click_number",
            "session_stop",
            "session_status",
        ):
            assert expected in tool_names
