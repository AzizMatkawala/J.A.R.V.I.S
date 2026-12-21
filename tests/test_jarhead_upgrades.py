"""Tests for the 6 Jarhead-inspired upgrades in JARVIS."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from jarvis.app import parse_hotkey_spec
from jarvis.assistant import JarvisAssistant
from jarvis.config import JarvisConfig
from jarvis.gmail_client import GmailClient
from jarvis.hands_guard import FocusSnapshot, HandsGuard, focus_changed
from jarvis.lanes import LaneScheduler, classify_tool_lane
from jarvis.ledger import DailyLedger
from jarvis.llm import AntigravityCLIClient, LLMResponse, LocalLLMClient, ToolCall
from jarvis.memory import MemoryStore
from jarvis.reflexes import match_reflex
from jarvis.voice import VoiceEngine


def test_reflex_matching_and_multi_action_guards() -> None:
    m_scroll = match_reflex("Jarvis, scroll down a bit")
    assert m_scroll is not None
    assert m_scroll.tool_name == "scroll_screen"
    assert m_scroll.arguments == {"direction": "down", "amount": 4}

    m_media = match_reflex("next song please")
    assert m_media is not None
    assert m_media.tool_name == "control_media"
    assert m_media.arguments == {"action": "next"}

    m_now = match_reflex("What's playing?")
    assert m_now is not None
    assert m_now.arguments == {"action": "now_playing"}

    m_vol = match_reflex("set volume to 35 percent")
    assert m_vol is not None
    assert m_vol.tool_name == "set_volume"
    assert m_vol.arguments == {"level": 35}

    m_open = match_reflex("open Safari")
    assert m_open is not None
    assert m_open.tool_name == "open_application"
    assert m_open.arguments == {"app_name": "Safari"}

    m_click = match_reflex("click Save button")
    assert m_click is not None
    assert m_click.tool_name == "click_ui_element"
    assert m_click.arguments == {"query": "Save"}

    # Ambiguous or multi-step phrases must fall back to the full LLM.
    assert match_reflex("open my latest email") is None
    assert match_reflex("scroll down and then open Safari") is None
    assert match_reflex("click Save and send the draft") is None


def test_assistant_reflex_bypasses_llm_and_logs_ledger(tmp_path: Path) -> None:
    cfg = JarvisConfig(config_dir=str(tmp_path), watch_screen=False)
    gmail = GmailClient(cfg.credentials_file, cfg.token_file)
    agy = MagicMock(spec=AntigravityCLIClient)
    llm = MagicMock(spec=LocalLLMClient)
    assistant = JarvisAssistant(cfg, llm=llm, agy=agy, gmail=gmail)

    with patch.object(assistant.tools, "run", return_value=json.dumps({"status": "scrolled", "direction": "down", "amount": 8})) as mock_run:
        reply = assistant.ask("scroll down")

    mock_run.assert_called_once_with("scroll_screen", {"direction": "down", "amount": 8})
    agy.chat_turn.assert_not_called()
    llm.chat.assert_not_called()
    assert "Scrolled down" in reply

    rows = assistant.ledger.read_recent(10)
    types = [r["type"] for r in rows]
    assert "reflex" in types
    assert "turn" in types
    assert any(r.get("via") == "reflex" for r in rows if r["type"] == "turn")


def test_hands_guard_ignores_own_posts_and_turn_trigger_but_catches_human() -> None:
    now_box = [100.0]
    counts = {"key": [10, 99.0], "click": [5, 99.0], "scroll": [3, 99.0]}

    def reader(kind: str) -> tuple[int, float]:
        c, last_ts = counts[kind]
        return c, now_box[0] - last_ts

    guard = HandsGuard(quiet_seconds=1.5, reader=reader, clock=lambda: now_box[0])

    # Trigger hotkey pressed 0.05s ago must NOT self-abort right after reset().
    counts["key"] = [11, 99.95]
    guard.reset()
    assert guard.check_human_active() is None

    # Own synthetic click does NOT trigger human abort.
    guard.mark_own_event("click", 1)
    counts["click"] = [6, 100.0]
    now_box[0] = 100.02
    assert guard.check_human_active() is None

    # Unexpected human keystroke event bumps session count -> aborts immediately!
    now_box[0] = 100.40
    counts["key"] = [12, 100.38]
    abort = guard.check_human_active()
    assert abort is not None
    assert abort["aborted"] is True
    assert abort["reason"] == "human_keyboard_override"

    # Quiet again after 1.5s window expires.
    now_box[0] = 102.0
    assert guard.check_human_active() is None


def test_type_text_aborts_when_focus_moves_mid_typing() -> None:
    from jarvis import ui_control

    snapshots = iter(
        [
            FocusSnapshot(pid=100, app_name="Notes", focused_role="AXTextArea", focused_title="Draft"),
            FocusSnapshot(pid=200, app_name="Finder", focused_role="AXWindow", focused_title="Desktop"),
        ]
    )
    fake_ev = object()
    with (
        patch("Quartz.CGEventSourceCreate", return_value=object()),
        patch("Quartz.CGEventCreateKeyboardEvent", return_value=fake_ev),
        patch("Quartz.CGEventSetFlags"),
        patch("Quartz.CGEventSetIntegerValueField"),
        patch("Quartz.CGEventPost"),
        patch("jarvis.hands_guard.read_focus_snapshot", side_effect=lambda: next(snapshots, FocusSnapshot(pid=200, app_name="Finder"))),
        patch("jarvis.hands_guard.FOCUS_CHECK_INTERVAL_SECONDS", 0.0),
    ):
        from jarvis.hands_guard import get_shared_hands_guard

        guard = get_shared_hands_guard()
        guard.reset()
        with patch.object(guard, "check_human_active", return_value=None):
            res = ui_control.type_text(
                "abcdef",
                method="keystrokes",
                guard_focus=True,
            )

    assert res.get("aborted") is True
    assert res.get("reason") == "focus_moved"
    assert res.get("new_app") == "Finder"
    assert res.get("chars_landed", 0) < 6


def test_focus_changed_helper() -> None:
    a = FocusSnapshot(pid=10, app_name="Notes", focused_role="AXTextArea", focused_title="Note 1")
    b = FocusSnapshot(pid=10, app_name="Notes", focused_role="AXTextArea", focused_title="Note 1")
    c = FocusSnapshot(pid=11, app_name="Safari", focused_role="AXTextField", focused_title="URL")
    assert focus_changed(a, b) is False
    assert focus_changed(a, c) is True


def test_whisper_context_hint_forwarded_to_model() -> None:
    captured_kwargs: dict[str, object] = {}

    class FakeModel:
        def transcribe(self, audio, **kwargs):
            captured_kwargs.update(kwargs)
            seg = MagicMock()
            seg.text = "open Opera GX"
            return [seg], None

    engine = VoiceEngine()
    engine._stt_model = FakeModel()  # type: ignore[assignment]
    out = engine.transcribe(
        np.zeros(1600, dtype=np.float32),
        context_hint="App: Opera GX; UI: Checkout, Search",
    )
    assert out == "open Opera GX"
    assert "Opera GX" in str(captured_kwargs.get("initial_prompt", ""))
    assert "Checkout" in str(captured_kwargs.get("initial_prompt", ""))


def test_circle_hotkey_parse_and_assistant_circle_context(tmp_path: Path) -> None:
    code, mods, hold, label = parse_hotkey_spec("control+option+c")
    assert code == 8
    assert mods == ("control", "option")
    assert hold is None
    assert label == "⌃⌥C"

    crop_img = tmp_path / "circle_selection.png"
    crop_img.write_bytes(b"png")

    cfg = JarvisConfig(
        config_dir=str(tmp_path),
        watch_screen=False,
        llm_provider="openai_compat",
    )
    gmail = GmailClient(cfg.credentials_file, cfg.token_file)
    llm = MagicMock(spec=LocalLLMClient)
    llm.chat.return_value = LLMResponse(content="That is the Submit button, sir.")
    assistant = JarvisAssistant(cfg, llm=llm, gmail=gmail)

    reply = assistant.ask(
        "click this",
        circle_selection={
            "path": str(crop_img),
            "x": 120,
            "y": 240,
            "w": 90,
            "h": 34,
            "snapped_element": {
                "role": "Button",
                "label": "Submit",
                "center_x": 165,
                "center_y": 257,
            },
        },
    )
    assert "Submit" in reply
    # Circle selection must skip reflexes and send the cropped image path to vision LLM.
    assert llm.chat.call_count == 1
    call_kwargs = llm.chat.call_args.kwargs
    assert call_kwargs["image_path"] == crop_img
    sent_prompt = llm.chat.call_args.args[0][-1]["content"]
    assert "Circle-to-Ask selection" in sent_prompt
    assert "Submit" in sent_prompt


def test_lanes_concurrent_background_and_serialized_screen() -> None:
    assert classify_tool_lane("control_media") == "background"
    assert classify_tool_lane("get_latest_emails") == "background"
    assert classify_tool_lane("click_ui_element") == "screen"
    assert classify_tool_lane("type_text") == "screen"

    active_screen = 0
    max_screen_parallel = 0
    bg_parallel = 0
    max_bg_parallel = 0
    counter_lock = threading.Lock()

    class DummyExecutor:
        def run(self, name: str, _args: dict) -> str:
            nonlocal active_screen, max_screen_parallel, bg_parallel, max_bg_parallel
            lane = classify_tool_lane(name)
            with counter_lock:
                if lane == "screen":
                    active_screen += 1
                    max_screen_parallel = max(max_screen_parallel, active_screen)
                else:
                    bg_parallel += 1
                    max_bg_parallel = max(max_bg_parallel, bg_parallel)
            time.sleep(0.05)
            with counter_lock:
                if lane == "screen":
                    active_screen -= 1
                else:
                    bg_parallel -= 1
            return json.dumps({"ok": name})

    scheduler = LaneScheduler(max_background_workers=3)
    try:
        res = scheduler.run_batch(
            DummyExecutor(),  # type: ignore[arg-type]
            [
                ("control_media", {"action": "next"}),
                ("get_system_status", {}),
                ("click_at", {"x": 10, "y": 10}),
                ("press_key", {"key": "return"}),
            ],
        )
    finally:
        scheduler.shutdown()

    assert len(res) == 4
    assert max_screen_parallel == 1
    assert max_bg_parallel >= 2


def test_memory_token_budget_and_relevance_ranking(tmp_path: Path) -> None:
    mem = MemoryStore(tmp_path / "memory.json", tmp_path / "instructions.txt")
    for idx in range(25):
        mem.save_memory(f"unrelated_fact_{idx}", f"noise value number {idx} " + ("x" * 30))
    mem.save_memory("favorite_browser", "Opera GX for web debugging")

    prompt = mem.format_for_prompt(query="open my browser Opera GX", max_tokens=120)
    assert "Opera GX" in prompt
    assert len(prompt) < 900  # Strictly budgeted rather than dumping all 25 entries


def test_daily_ledger_and_concurrent_tool_batch_in_assistant(tmp_path: Path) -> None:
    cfg = JarvisConfig(
        config_dir=str(tmp_path),
        watch_screen=False,
        llm_provider="openai_compat",
    )
    gmail = GmailClient(cfg.credentials_file, cfg.token_file)
    llm = MagicMock(spec=LocalLLMClient)
    llm.chat.side_effect = [
        LLMResponse(
            content="",
            tool_calls=[
                ToolCall(id="1", name="get_system_status", arguments={}),
                ToolCall(id="2", name="control_media", arguments={"action": "now_playing"}),
            ],
        ),
        LLMResponse(content="Systems nominal and music checked, sir."),
    ]
    assistant = JarvisAssistant(cfg, llm=llm, gmail=gmail)
    with patch.object(assistant.tools, "_control_media", return_value={"app": "Music", "state": "playing"}):
        reply = assistant.ask("check system status and see what's playing on music right now")

    assert "Systems nominal" in reply
    entries = assistant.ledger.read_recent(20)
    tool_entries = [e for e in entries if e["type"] == "tool"]
    assert {e["tool"] for e in tool_entries} >= {"get_system_status", "control_media"}
    assert all(e["lane"] == "background" for e in tool_entries)
