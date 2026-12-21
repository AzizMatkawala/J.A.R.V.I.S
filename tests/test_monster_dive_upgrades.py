"""Tests for the 6 adopted Monster Dive upgrades (#1, #3, #4, #5, #6, #7; #2 excluded)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from jarvis.assistant import JarvisAssistant
from jarvis.config import JarvisConfig, load_config, save_config
from jarvis.gmail_client import GmailClient
from jarvis.lanes import classify_tool_lane
from jarvis.ledger import DailyLedger, estimate_cost_usd, estimate_tokens
from jarvis.llm import AntigravityCLIClient, LocalLLMClient
from jarvis.overlay import SkydiveOverlay
from jarvis.reflexes import execute_reflex, is_stop_phrase, match_reflex
from jarvis.ui_control import compute_window_rect
from jarvis.voice import VoiceEngine


def test_keychain_secret_migration_and_resolution(tmp_path: Path) -> None:
    fake_store: dict[str, str] = {}

    def fake_set(account: str, value: str, service: str = "com.local.jarvis") -> bool:
        fake_store[f"{service}:{account}"] = value
        return True

    def fake_get(account: str, service: str = "com.local.jarvis") -> str:
        return fake_store.get(f"{service}:{account}", "")

    cfg = JarvisConfig(
        config_dir=str(tmp_path),
        gemini_api_key="gem-secret-123",
        openai_compat_api_key="oai-secret-456",
        use_keychain=True,
    )
    with patch("jarvis.config.set_secret", side_effect=fake_set), patch(
        "jarvis.config.get_secret", side_effect=fake_get
    ):
        save_config(cfg, store_secrets_in_keychain=True)
        raw_json = json.loads(cfg.config_file.read_text(encoding="utf-8"))
        assert raw_json["gemini_api_key"] == ""
        assert raw_json["openai_compat_api_key"] == ""

        reloaded = load_config(tmp_path)
        assert reloaded.gemini_api_key == ""
        assert reloaded.resolved_gemini_api_key() == "gem-secret-123"
        assert reloaded.resolved_openai_compat_api_key() == "oai-secret-456"


def test_stop_words_and_quiet_time_session_reset(tmp_path: Path) -> None:
    assert is_stop_phrase("bas") is True
    assert is_stop_phrase("Jarvis, stop listening please!") is True
    assert is_stop_phrase("ruko") is True
    assert is_stop_phrase("open Safari") is False

    cfg = JarvisConfig(
        config_dir=str(tmp_path),
        watch_screen=False,
        session_idle_reset_seconds=30,
    )
    gmail = GmailClient(cfg.credentials_file, cfg.token_file)
    agy = MagicMock(spec=AntigravityCLIClient)
    llm = MagicMock(spec=LocalLLMClient)
    assistant = JarvisAssistant(cfg, llm=llm, agy=agy, gmail=gmail)
    assistant.history = [{"role": "user", "content": "old turn"}]
    assistant._agy_conversation_id = "conv-old"
    assistant._last_turn_ts = 100.0

    # Stop word halts immediately without invoking LLM.
    with patch.object(assistant.tools, "abort_all") as mock_abort:
        reply = assistant.ask("bas")
    mock_abort.assert_called_once()
    agy.chat_turn.assert_not_called()
    llm.chat.assert_not_called()
    assert "Standing by" in reply

    # After quiet-time exceeds 30s, conversation state auto-resets.
    with patch("jarvis.assistant.time.monotonic", return_value=200.0), patch.object(
        assistant.tools, "run", return_value=json.dumps({"status": "scrolled"})
    ):
        assistant.ask("scroll down")
    assert assistant.history == []
    assert assistant._agy_conversation_id is None


def test_window_tiling_rects_and_reflexes() -> None:
    assert classify_tool_lane("arrange_window") == "screen"
    assert compute_window_rect("left_half", 0, 24, 1440, 876) == (0, 24, 720, 876)
    assert compute_window_rect("right", 0, 24, 1440, 876) == (720, 24, 720, 876)
    assert compute_window_rect("maximize", 0, 24, 1440, 876) == (0, 24, 1440, 876)
    assert compute_window_rect("top_left", 0, 24, 1440, 876) == (0, 24, 720, 438)
    assert compute_window_rect("bogus", 0, 24, 1440, 876) is None

    m1 = match_reflex("put Chrome on the left half")
    assert m1 is not None and m1.tool_name == "arrange_window"
    assert m1.arguments == {"position": "left_half", "app_name": "Chrome"}

    m2 = match_reflex("maximize Opera GX")
    assert m2 is not None and m2.arguments == {"position": "maximize", "app_name": "Opera GX"}

    m3 = match_reflex("Safari right half")
    assert m3 is not None and m3.arguments == {"position": "right_half", "app_name": "Safari"}

    m4 = match_reflex("Chrome left half mein kar do")
    assert m4 is not None and m4.arguments == {"position": "left_half", "app_name": "Chrome"}


def test_post_action_verification_reflex_replies() -> None:
    tools = MagicMock()

    tools.run.return_value = json.dumps({"status": "ok", "volume": 42, "verified": False})
    handled, msg = execute_reflex(match_reflex("set volume to 30"), tools, user_title="sir")  # type: ignore[arg-type]
    assert handled is True and "42 percent" in msg

    tools.run.return_value = json.dumps({"status": "ok", "dark_mode": False, "verified": True})
    handled, msg = execute_reflex(match_reflex("dark mode off"), tools, user_title="sir")  # type: ignore[arg-type]
    assert handled is True and "off" in msg

    tools.run.return_value = json.dumps({"app": "Music", "player_state": "paused", "state_changed": True})
    handled, msg = execute_reflex(match_reflex("pause music"), tools, user_title="sir")  # type: ignore[arg-type]
    assert handled is True and "paused" in msg

    tools.run.return_value = json.dumps({"status": "arranged", "app": "Safari", "position": "left_half", "verified": False})
    handled, msg = execute_reflex(match_reflex("Safari left half"), tools, user_title="sir")  # type: ignore[arg-type]
    assert handled is True and "didn't settle" in msg


def test_orb_visibility_modes_and_reset_position() -> None:
    overlay = SkydiveOverlay()
    overlay._screen_w = 1440.0
    overlay._screen_h = 900.0

    overlay.set_orb_mode("active")
    assert overlay._state.orb_visible is False
    overlay.set_orb_state("listening", 0.5)
    assert overlay._state.orb_visible is True
    overlay.set_orb_state("idle", 0.0)
    assert overlay._state.orb_visible is False

    overlay.set_orb_mode("hidden")
    overlay.set_orb_state("thinking")
    assert overlay._state.orb_visible is False

    overlay.set_orb_mode("always")
    assert overlay._state.orb_visible is True
    dx, dy = overlay.reset_orb_position()
    assert dx > 1000.0 and dy == 84.0


def test_ledger_7day_summary_and_cached_voice_preview(tmp_path: Path) -> None:
    assert estimate_tokens("hello world!") > 0
    assert estimate_cost_usd("reflex", "", 100, 100) == 0.0
    assert estimate_cost_usd("gemini", "gemini-4-live", 1000, 1000) > 0.0

    ledger = DailyLedger(tmp_path / "ledger")
    ledger.record_turn("ask", "scroll down", "Scrolled down, sir.", 12.0, via="reflex")
    ledger.record_turn("ask", "summarize emails", "You have two unread.", 850.0, via="gemini", model="gemini-4-live")
    ledger.record_tool_call("get_latest_emails", "background", 210.0, ok=True)

    stats = ledger.summary(days=7)
    assert stats["total_turns"] == 2
    assert stats["total_reflexes"] == 1
    assert stats["total_llm_turns"] == 1
    assert stats["total_tokens"] > 0
    assert stats["total_cost_usd"] > 0.0
    assert stats["top_tools"][0][0] == "get_latest_emails"

    text = ledger.format_summary(days=7)
    assert "Last 7 days" in text
    assert "get_latest_emails" in text

    # Confirm second voice preview hits local cache instead of re-synthesizing.
    voice = VoiceEngine(tts_engine="system", voice_name="Daniel")
    cache_dir = tmp_path / "previews"
    calls = {"n": 0}

    def fake_say(cmd, **_kw):
        calls["n"] += 1
        out_idx = cmd.index("-o") + 1
        Path(cmd[out_idx]).write_bytes(b"aiff-bytes")
        return MagicMock(returncode=0)

    with patch("jarvis.voice.subprocess.run", side_effect=fake_say):
        first = voice.preview_voice("Systems online, sir.", cache_dir=cache_dir, play=False)
        second = voice.preview_voice("Systems online, sir.", cache_dir=cache_dir, play=False)

    assert first["cached"] is False
    assert second["cached"] is True
    assert first["path"] == second["path"]
    assert calls["n"] == 1
