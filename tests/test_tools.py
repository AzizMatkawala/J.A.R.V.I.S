"""Tests for local Mac and Gmail tool dispatching."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jarvis.gmail_client import GmailClient
from jarvis.tools import ToolExecutor, is_command_blocked


def test_unknown_tool_returns_error_json(tmp_path: Path) -> None:
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(executor.run("nonexistent_tool", {}))
    assert "error" in out


def test_open_url_validates_scheme(tmp_path: Path) -> None:
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(executor.run("open_url", {"url": "file:///etc/passwd"}))
    assert "error" in out


def test_system_status_returns_time_load_and_disk(tmp_path: Path) -> None:
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(executor.run("get_system_status", {}))
    assert "local_time" in out
    assert "cpu_load_1m" in out
    assert "disk_free_gb" in out


def test_dangerous_shell_commands_are_blocked(tmp_path: Path) -> None:
    assert is_command_blocked("sudo rm -rf /") is not None
    assert is_command_blocked("rm -rf ~") is not None
    assert is_command_blocked("ls -la ~/.ollama") is None

    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(executor.run("run_shell_command", {"command": "sudo whoami"}))
    assert "error" in out


def test_shell_command_executes_when_enabled(tmp_path: Path) -> None:
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(executor.run("run_shell_command", {"command": "echo jarvis_ok"}))
    assert out["returncode"] == 0
    assert out["stdout"] == "jarvis_ok"


def test_shell_command_blocked_when_mac_control_disabled(tmp_path: Path) -> None:
    executor = ToolExecutor(
        GmailClient(tmp_path / "c.json", tmp_path / "t.json"),
        allow_mac_control=False,
    )
    out = json.loads(executor.run("run_shell_command", {"command": "echo hi"}))
    assert "disabled" in out["error"].lower()


def test_trash_path_protects_home_and_system_dirs(tmp_path: Path) -> None:
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(executor.run("trash_path", {"path": "~"}))
    assert "protected" in out["error"].lower()


def test_ui_tools_require_accessibility_when_untrusted(tmp_path: Path, monkeypatch) -> None:
    import jarvis.tools as tools_mod

    monkeypatch.setattr(tools_mod, "is_accessibility_trusted", lambda prompt=False: False)
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(executor.run("press_key", {"key": "down"}))
    assert out["needs_accessibility"] is True

    reels = json.loads(executor.run("auto_scroll_reels", {"action": "start", "interval_seconds": 10}))
    assert reels["needs_accessibility"] is True


def test_auto_scroll_reels_start_and_stop(tmp_path: Path, monkeypatch) -> None:
    import jarvis.tools as tools_mod

    monkeypatch.setattr(tools_mod, "is_accessibility_trusted", lambda prompt=False: True)
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    started = json.loads(
        executor.run("auto_scroll_reels", {"action": "start", "interval_seconds": 5, "mode": "down_arrow"})
    )
    assert started["status"] == "started"
    assert started["interval_seconds"] == 5.0

    stopped = json.loads(executor.run("auto_scroll_reels", {"action": "stop"}))
    assert stopped["status"] == "stopped"


def test_skydive_overlay_point_and_highlight_and_abort(tmp_path: Path, monkeypatch) -> None:
    import jarvis.tools as tools_mod
    from jarvis.overlay import SkydiveOverlay

    overlay = SkydiveOverlay()
    executor = ToolExecutor(
        GmailClient(tmp_path / "c.json", tmp_path / "t.json"),
        config_dir=tmp_path,
        overlay=overlay,
    )
    pt = json.loads(executor.run("point_at", {"x": 300, "y": 400, "label": "Click here"}))
    assert pt["status"] == "pointing"
    assert overlay._state.pointer_visible is True

    box = json.loads(
        executor.run("highlight_box", {"x": 100, "y": 100, "width": 200, "height": 50, "label": "Menu"})
    )
    assert box["status"] == "highlighted"
    assert overlay._state.box_visible is True

    executor.abort_all()
    assert executor.abort_event.is_set()
    assert overlay._state.pointer_visible is False
    assert overlay._state.box_visible is False

    monkeypatch.setattr(tools_mod, "is_accessibility_trusted", lambda prompt=False: False)
    click_err = json.loads(executor.run("click_at", {"x": 10, "y": 20}))
    assert click_err["needs_accessibility"] is True


def test_parse_hotkey_spec() -> None:
    from jarvis.app import parse_hotkey_spec

    code, mods, hold, label = parse_hotkey_spec("return+space")
    assert code == 49
    assert mods == ()
    assert hold == 36
    assert label == "Return+Space"

    code2, mods2, hold2, label2 = parse_hotkey_spec("option+shift+space")
    assert code2 == 49
    assert mods2 == ("option", "shift")
    assert hold2 is None
    assert label2 == "⌥⇧Space"

    code3, mods3, hold3, label3 = parse_hotkey_spec("ctrl+opt+j")
    assert code3 == 38
    assert mods3 == ("control", "option")
    assert hold3 is None
    assert label3 == "⌃⌥J"


def test_memory_store_and_instructions(tmp_path: Path) -> None:
    from jarvis.memory import MemoryStore

    mem = MemoryStore(tmp_path / "memory.json", tmp_path / "instructions.txt")
    mem.save_instructions("Prefer Apple Mail over Gmail.")
    saved = mem.save_memory("Preferred Browser", "Opera GX")
    assert saved["status"] == "saved"
    assert saved["key"] == "preferred_browser"

    prompt_text = mem.format_for_prompt()
    assert "Prefer Apple Mail over Gmail." in prompt_text
    assert "Opera GX" in prompt_text

    assert mem.forget_memory("preferred_browser")["status"] == "forgotten"
    mem.reset_memories()
    assert mem.list_memories() == {}


def test_overlay_drawings_and_sentence_split(tmp_path: Path) -> None:
    from jarvis.overlay import SkydiveOverlay
    from jarvis.voice import split_sentences

    overlay = SkydiveOverlay()
    executor = ToolExecutor(
        GmailClient(tmp_path / "c.json", tmp_path / "t.json"),
        config_dir=tmp_path,
        overlay=overlay,
    )
    assert json.loads(executor.run("draw_circle", {"x": 100, "y": 200, "radius": 40, "label": "Look"}))["status"] == "circle_drawn"
    assert json.loads(executor.run("draw_arrow", {"x1": 10, "y1": 10, "x2": 100, "y2": 100}))["status"] == "arrow_drawn"
    assert json.loads(executor.run("draw_note", {"x": 50, "y": 50, "text": "Settings"}))["status"] == "note_drawn"
    assert json.loads(executor.run("draw_sketch", {"points": [[0, 0], [10, 20], [30, 40]]}))["status"] == "sketch_drawn"

    executor.abort_all()
    assert overlay._state.circle_visible is False
    assert overlay._state.arrow_visible is False
    assert overlay._state.note_visible is False
    assert overlay._state.sketch_points == []

    clauses = split_sentences(
        "I have opened Opera GX and loaded your Mega Enterprises tab as requested, sir. "
        "Shall I also check your inbox for any updates?"
    )
    assert len(clauses) == 2


def test_element_matching_and_ui_tool_dispatch(tmp_path: Path, monkeypatch) -> None:
    import jarvis.tools as tools_mod
    from jarvis.ui_control import score_element_match

    exact = score_element_match("Add to Cart", "Add to Cart", "Button")
    partial = score_element_match("Add to Cart", "Add to Cart now", "Button")
    passive = score_element_match("Add to Cart", "Add to Cart", "StaticText")
    wrong_role = score_element_match("Add to Cart", "Add to Cart", "StaticText", role_filter="Button")

    assert exact > partial
    assert exact > passive
    assert wrong_role == 0.0

    monkeypatch.setattr(tools_mod, "is_accessibility_trusted", lambda prompt=False: False)
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    err = json.loads(executor.run("click_ui_element", {"query": "Play"}))
    assert err["needs_accessibility"] is True

    monkeypatch.setattr(tools_mod, "is_accessibility_trusted", lambda prompt=False: True)
    monkeypatch.setattr(
        tools_mod,
        "click_ui_element",
        lambda **kwargs: {"status": "pressed_element", "method": "AXPress", "label": kwargs["query"]},
    )
    ok = json.loads(executor.run("click_ui_element", {"query": "Add to Cart"}))
    assert ok["status"] == "pressed_element"
    assert ok["method"] == "AXPress"

    monkeypatch.setattr(
        tools_mod,
        "type_in_ui_element",
        lambda **kwargs: {"status": "typed_in_element", "label": kwargs["query"], "length": len(kwargs["text"])},
    )
    typed = json.loads(executor.run("type_in_ui_element", {"query": "Search", "text": "Techno Gamerz"}))
    assert typed["status"] == "typed_in_element"
    assert typed["length"] == 13


def test_life_memory_and_cross_session_search(tmp_path: Path) -> None:
    from jarvis.memory import MemoryStore

    mem = MemoryStore(tmp_path / "memory.json", tmp_path / "instructions.txt")
    mem.save_memory("favorite_music", "Hindi")
    logged = mem.log_life_event("Applying to Global Summer Exchange Program", category="study")
    assert logged["status"] == "logged"
    mem.record_turn("Play my Hindi playlist", "Playing your Hindi playlist now, sir.")

    found = mem.search_memory("exchange")
    assert len(found["life_events"]) == 1
    assert "Global Summer Exchange" in found["life_events"][0]["summary"]

    prompt = mem.format_for_prompt()
    assert "Global Summer Exchange" in prompt
    assert "Play my Hindi playlist" in prompt
    assert mem.forget_memory(logged["id"])["status"] == "forgotten"


def test_background_task_and_reminder_lifecycle(tmp_path: Path) -> None:
    import time
    from jarvis.background import BackgroundManager

    notified: list[tuple[str, str]] = []
    bg = BackgroundManager(on_notify=lambda t, m: notified.append((t, m)))
    executor = ToolExecutor(
        GmailClient(tmp_path / "c.json", tmp_path / "t.json"),
        config_dir=tmp_path,
        background=bg,
    )

    started = json.loads(
        executor.run("run_background_task", {"name": "Quick echo", "command": "echo done_bg"})
    )
    assert started["status"] == "started"

    for _ in range(30):
        tasks = json.loads(executor.run("list_background_tasks", {}))["tasks"]
        if tasks and tasks[0]["status"] == "completed":
            break
        time.sleep(0.05)

    assert tasks[0]["status"] == "completed"
    assert "done_bg" in tasks[0]["output"]
    assert len(notified) >= 1

    rem = json.loads(
        executor.run("schedule_reminder", {"message": "Check build", "delay_seconds": 60})
    )
    assert rem["status"] == "scheduled"
    cancelled = json.loads(executor.run("cancel_background_task", {"task_id": rem["task_id"]}))
    assert cancelled["status"] == "cancelled"
    bg.stop_all()


def test_shortcuts_and_media_playlist_matching(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    import jarvis.tools as tools_mod

    def fake_run(cmd, **_kwargs):
        class Proc:
            returncode = 0
            stdout = ""
            stderr = ""

        p = Proc()
        if cmd == ["/usr/bin/shortcuts", "list"]:
            p.stdout = "Water Eject\nMorning Routine\n"
        elif cmd[:3] == ["/usr/bin/shortcuts", "run", "Water Eject"]:
            p.stdout = "Done"
        elif "get name of user playlists" in cmd[-1]:
            p.stdout = "Music, Hindi , White Girl Music \n"
        elif "play playlist" in cmd[-1]:
            assert 'play playlist "Hindi "' in cmd[-1]
            p.stdout = ""
        elif "player state" in cmd[-1]:
            p.stdout = "playing | Kesariya | Arijit Singh\n"
        return p

    monkeypatch.setattr(tools_mod.subprocess, "run", fake_run)
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))

    sc = json.loads(executor.run("run_shortcut", {"name": "water eject"}))
    assert sc["status"] == "ok"
    assert sc["shortcut"] == "Water Eject"

    played = json.loads(
        executor.run("control_media", {"action": "play_playlist", "query": "Hindi", "app": "music"})
    )
    assert played["player_state"] == "playing"
    assert played["playlist"] == "Hindi"
    assert played["track"] == "Kesariya"


def test_warm_agy_pipe_session_handles_multi_turn_and_reset(tmp_path: Path) -> None:
    import io
    from jarvis.llm import AntigravityCLIClient

    agy = AntigravityCLIClient(workdir=tmp_path)
    stream_lines = "\n".join(
        [
            json.dumps({"event": "init", "conversation_id": "warm-1"}),
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "conversation_id": "warm-1",
                        "status": "SUCCESS",
                        "structured_output": {"action": "reply", "text": "Ready, sir."},
                    },
                }
            ),
        ]
    ) + "\n"

    class FakeProc:
        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(stream_lines)
            self.stderr = io.StringIO("")
            self.terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

    fake = FakeProc()
    agy._ensure_pipe = lambda *_args: fake  # type: ignore[method-assign]
    resp = agy.chat_turn("Status check")
    assert resp.content == "Ready, sir."
    assert resp.conversation_id == "warm-1"

    agy._pipe_proc = fake  # type: ignore[assignment]
    agy.reset_session()
    assert fake.terminated is True


def test_retina_coordinate_calibration_and_click_at(tmp_path: Path, monkeypatch) -> None:
    import jarvis.tools as tools_mod
    import jarvis.ui_control as ui_mod

    retina_info = {
        "logical_width": 1440,
        "logical_height": 900,
        "pixel_width": 2880,
        "pixel_height": 1800,
        "backing_scale": 2.0,
        "scale_x": 2.0,
        "scale_y": 2.0,
        "displays": [
            {
                "index": 0,
                "is_primary": True,
                "x": 0.0,
                "y": 0.0,
                "width": 1440.0,
                "height": 900.0,
                "backing_scale": 2.0,
                "pixel_width": 2880,
                "pixel_height": 1800,
            }
        ],
    }

    auto_px = ui_mod.calibrate_coordinates(2000, 1200, display_info=retina_info)
    assert auto_px["coordinate_space"] == "auto_retina_pixels"
    assert (auto_px["x"], auto_px["y"]) == (1000.0, 600.0)

    explicit_px = ui_mod.calibrate_coordinates(
        800, 600, coordinate_space="pixels", display_info=retina_info
    )
    assert (explicit_px["x"], explicit_px["y"]) == (400.0, 300.0)

    img_scaled = ui_mod.calibrate_coordinates(
        800,
        600,
        coordinate_space="auto",
        image_width=2880,
        image_height=1800,
        offset_x=2.0,
        offset_y=-1.0,
        display_info=retina_info,
    )
    assert img_scaled["coordinate_space"] == "auto_image_scaled"
    assert (img_scaled["x"], img_scaled["y"]) == (402.0, 299.0)

    norm = ui_mod.calibrate_coordinates(
        500, 500, coordinate_space="normalized_1000", display_info=retina_info
    )
    assert (norm["x"], norm["y"]) == (720.0, 450.0)

    monkeypatch.setattr(tools_mod, "is_accessibility_trusted", lambda prompt=False: True)
    seen_calls: list[dict[str, Any]] = []

    def fake_click_at(x: float, y: float, **kwargs: Any) -> dict[str, Any]:
        seen_calls.append({"x": x, "y": y, **kwargs})
        cal = ui_mod.calibrate_coordinates(
            x,
            y,
            coordinate_space=kwargs["coordinate_space"],
            image_width=kwargs["image_width"],
            image_height=kwargs["image_height"],
            offset_x=kwargs["offset_x"],
            offset_y=kwargs["offset_y"],
            display_info=retina_info,
        )
        return {"status": "clicked", "x": round(cal["x"]), "y": round(cal["y"])}

    monkeypatch.setattr(tools_mod, "click_at", fake_click_at)
    executor = ToolExecutor(
        GmailClient(tmp_path / "c.json", tmp_path / "t.json"),
        click_offset_x=1.0,
        click_offset_y=-2.0,
    )
    res = json.loads(executor.run("click_at", {"x": 2000, "y": 1200}))
    assert res["status"] == "clicked"
    assert (res["x"], res["y"]) == (1001, 598)
    assert seen_calls[0]["coordinate_space"] == "auto"

    cal_report = json.loads(executor.run("calibrate_pointer", {"probe": False}))
    assert cal_report["status"] == "calibrated"
    assert cal_report["logical_width"] >= 800


def test_playwright_dom_inspect_and_click_and_mcp_bridge(tmp_path: Path) -> None:
    from urllib.parse import quote
    from jarvis.browser_mcp import BrowserController, create_mcp_server
    from jarvis.mcp_bridge import MCPClientBridge

    browser = BrowserController(
        headless=True,
        profile_dir=tmp_path / "pw-profile",
        screenshot_path=tmp_path / "shot.png",
    )
    executor = ToolExecutor(
        GmailClient(tmp_path / "c.json", tmp_path / "t.json"),
        config_dir=tmp_path,
        browser=browser,
    )
    html = (
        "<html><body>"
        "<input id='q' placeholder='Search query' />"
        "<select id='tier' aria-label='Plan'><option value='free'>Free</option><option value='pro'>Pro</option></select>"
        "<button id='go' onclick=\"document.getElementById('out').textContent="
        "document.getElementById('q').value + '|' + document.getElementById('tier').value\">Launch</button>"
        "<div id='out'>idle</div>"
        "</body></html>"
    )
    try:
        nav = json.loads(
            executor.run("browser_navigate", {"url": f"data:text/html,{quote(html)}"})
        )
        assert nav["status"] == "navigated"

        snap = json.loads(executor.run("browser_snapshot", {}))
        assert snap["status"] == "ok"
        assert snap["element_count"] >= 3
        launch_el = next(el for el in snap["elements"] if "Launch" in el["name"])

        typed = json.loads(
            executor.run("browser_type", {"target": "Search query", "text": "DOM ready"})
        )
        assert typed["status"] == "typed"

        sel = json.loads(
            executor.run("browser_select_option", {"target": "Plan", "value": "Pro"})
        )
        assert sel["status"] == "selected"

        clicked = json.loads(executor.run("browser_click", {"ref": launch_el["ref"]}))
        assert clicked["status"] == "clicked"

        ev = json.loads(
            executor.run("browser_eval", {"script": "document.getElementById('out').textContent"})
        )
        assert ev["result"] == "DOM ready|pro"

        mcp_server = create_mcp_server(browser)
        assert mcp_server.name == "playwright"

        mcp_cfg = tmp_path / "mcp_config.json"
        mcp_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "chrome-devtools": {
                            "command": "npx",
                            "args": ["-y", "chrome-devtools-mcp@latest"],
                            "disabled": False,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        servers = MCPClientBridge(mcp_cfg).list_servers()
        assert [s["name"] for s in servers["servers"]] == ["chrome-devtools"]
    finally:
        browser.close()


def test_scrapling_parser_and_scrape_webpage_dispatch(tmp_path: Path, monkeypatch) -> None:
    import jarvis.tools as tools_mod
    from jarvis.web_scraper import parse_scraped_html

    html = (
        "<html><head><title>Coorg Stays</title></head><body>"
        "<div class='card'><h3>Old Kent Estates</h3><span class='rate'>Rs 80,262</span></div>"
        "<div class='card'><h3>Luxury Villa</h3><span class='rate'>£420.50</span></div>"
        "</body></html>"
    )
    parsed = parse_scraped_html(
        html,
        url="https://example.com/stays",
        selector=".card h3",
        extract_prices=True,
    )
    assert parsed["title"] == "Coorg Stays"
    assert parsed["matches"] == ["Old Kent Estates", "Luxury Villa"]
    price_vals = [p["price"] for p in parsed["prices"]]
    assert any("80,262" in p for p in price_vals)
    assert any("420.50" in p for p in price_vals)

    monkeypatch.setattr(tools_mod, "scrape_webpage", lambda **kwargs: parsed)
    executor = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    out = json.loads(
        executor.run(
            "scrape_webpage",
            {"url": "https://example.com/stays", "selector": ".card h3", "extract_prices": True},
        )
    )
    assert out["status"] == "ok"
    assert out["match_count"] == 2


def test_uk_legal_parsers_citations_and_dispatch(tmp_path: Path, monkeypatch) -> None:
    import jarvis.tools as tools_mod
    from jarvis.uk_legal import (
        parse_caselaw_feed,
        parse_caselaw_xml,
        parse_legislation_feed,
        parse_legislation_xml,
        resolve_neutral_citation,
    )

    cite = resolve_neutral_citation("[2020] UKSC 42")
    assert cite is not None
    assert cite["tna_slug"] == "uksc/2020/42"
    assert cite["bailii_url"] == "https://www.bailii.org/uk/cases/UKSC/2020/42.html"

    cite_comm = resolve_neutral_citation("[2026] EWHC 2355 (Comm)")
    assert cite_comm is not None
    assert cite_comm["tna_slug"] == "ewhc/comm/2026/2355"
    assert cite_comm["bailii_url"] == "https://www.bailii.org/ew/cases/EWHC/Comm/2026/2355.html"

    atom_leg = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://www.legislation.gov.uk/id/ukpga/2015/15</id>
        <title>Consumer Rights Act 2015</title>
        <link href="http://www.legislation.gov.uk/ukpga/2015/15"/>
        <link rel="alternate" type="application/xml" href="http://www.legislation.gov.uk/ukpga/2015/15/data.xml"/>
        <updated>2026-10-29T12:41:02Z</updated>
      </entry>
    </feed>"""
    leg_hits = parse_legislation_feed(atom_leg)
    assert len(leg_hits) == 1
    assert leg_hits[0]["path"] == "ukpga/2015/15"

    statute_xml = """<Legislation xmlns="http://www.legislation.gov.uk/namespaces/legislation"
      xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:title>Consumer Rights Act 2015</dc:title>
      <Body><P1group><Title>Goods to be of satisfactory quality</Title>
        <P1><Pnumber>9</Pnumber><P2><Pnumber>1</Pnumber><P2para><Text>Every contract to supply goods includes satisfactory quality.</Text></P2para></P2></P1>
      </P1group></Body>
    </Legislation>"""
    parsed_leg = parse_legislation_xml(statute_xml)
    assert parsed_leg["title"] == "Consumer Rights Act 2015"
    assert "(1) Every contract to supply goods" in parsed_leg["text"]

    atom_case = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:tna="https://caselaw.nationalarchives.gov.uk">
      <entry>
        <title>Intralinks Inc v Nexans SA</title>
        <published>2026-09-17T00:00:00+00:00</published>
        <author><name>High Court</name></author>
        <link rel="alternate" href="https://caselaw.nationalarchives.gov.uk/ewhc/comm/2026/2355"/>
        <link rel="alternate" type="application/akn+xml" href="https://caselaw.nationalarchives.gov.uk/ewhc/comm/2026/2355/data.xml"/>
        <tna:identifier slug="ewhc/comm/2026/2355" type="ukncn">[2026] EWHC 2355 (Comm)</tna:identifier>
      </entry>
    </feed>"""
    case_hits = parse_caselaw_feed(atom_case)
    assert case_hits[0]["citation"] == "[2026] EWHC 2355 (Comm)"
    assert case_hits[0]["bailii_url"] == "https://www.bailii.org/ew/cases/EWHC/Comm/2026/2355.html"

    akn_xml = """<akomaNtoso xmlns="http://docs.oasis-open.org/legaldocml/ns/akn/3.0" xmlns:uk="https://caselaw.nationalarchives.gov.uk/akn">
      <judgment name="judgment"><meta><identification><FRBRWork><FRBRdate date="2026-09-17" name="judgment"/><FRBRname value="Intralinks Inc v Nexans SA"/></FRBRWork></identification>
      <proprietary><uk:cite>[2026] EWHC 2355 (Comm)</uk:cite><uk:court>EWHC</uk:court></proprietary></meta>
      <judgmentBody><paragraph><num>1.</num><content><p>Jurisdiction resolved.</p></content></paragraph></judgmentBody></judgment>
    </akomaNtoso>"""
    parsed_case = parse_caselaw_xml(akn_xml, paragraph="1")
    assert parsed_case["citation"] == "[2026] EWHC 2355 (Comm)"
    assert "[1.] Jurisdiction resolved." in parsed_case["text"]

    monkeypatch.setattr(tools_mod, "search_legislation", lambda **kw: {"status": "ok", "results": leg_hits})
    monkeypatch.setattr(tools_mod, "read_legislation", lambda **kw: {"status": "ok", **parsed_leg})
    monkeypatch.setattr(tools_mod, "read_caselaw", lambda **kw: {"status": "ok", **parsed_case})
    monkeypatch.setattr(tools_mod, "bailii_lookup", lambda **kw: {"status": "ok", "bailii_direct_url": cite["bailii_url"]})

    ex = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    assert json.loads(ex.run("uk_legal_search", {"source": "legislation", "query": "Consumer Rights"}))["status"] == "ok"
    assert json.loads(ex.run("uk_legislation_read", {"target": "ukpga/2015/15", "section": "9"}))["title"] == "Consumer Rights Act 2015"
    assert json.loads(ex.run("uk_caselaw_read", {"target": "[2026] EWHC 2355 (Comm)"}))["citation"] == "[2026] EWHC 2355 (Comm)"
    assert "UKSC/2020/42.html" in json.loads(ex.run("bailii_lookup", {"query": "[2020] UKSC 42"}))["bailii_direct_url"]


def test_apple_calendar_and_reminders_cli_and_dispatch(tmp_path: Path, monkeypatch) -> None:
    import jarvis.apple_pim as pim

    calls: list[dict[str, Any]] = []

    def fake_run(cmd, capture_output=True, text=True, timeout=15):
        class Proc:
            returncode = 0
            stderr = ""
            stdout = ""

        p = Proc()
        payload = json.loads(cmd[-1]) if len(cmd) > 5 and cmd[-1].startswith("{") else {}
        calls.append({"cmd": cmd, "payload": payload})
        script = cmd[4]
        if "cal.events.push" in script:
            p.stdout = json.dumps({"status": "created", "title": payload["title"], "calendar": payload["calendar_name"]})
        elif "cal.events.remove" in script:
            p.stdout = json.dumps({"status": "deleted", "title": payload["title"]})
        elif "Application('Calendar')" in script:
            p.stdout = json.dumps({"status": "ok", "count": 1, "events": [{"title": "Moot Final", "calendar": "Calendar"}]})
        elif "targetList.reminders.push" in script:
            p.stdout = json.dumps({"status": "created", "title": payload["title"], "list": payload["list_name"]})
        elif "r.completed = true" in script:
            p.stdout = json.dumps({"status": "completed", "title": payload["title"]})
        else:
            p.stdout = json.dumps({"status": "ok", "count": 1, "reminders": [{"title": "Submit AKC", "list": "Reminders"}]})
        return p

    monkeypatch.setattr(pim.subprocess, "run", fake_run)
    ex = ToolExecutor(GmailClient(tmp_path / "c.json", tmp_path / "t.json"))

    ev_list = json.loads(ex.run("apple_calendar_list", {"days": 7}))
    assert ev_list["events"][0]["title"] == "Moot Final"

    ev_new = json.loads(
        ex.run(
            "apple_calendar_create",
            {"title": "Moot Prep", "start_iso": "2026-12-16T14:15:00", "location": "Somerset House"},
        )
    )
    assert ev_new["status"] == "created"
    assert calls[-1]["payload"]["start_ms"] > 0

    ev_del = json.loads(ex.run("apple_calendar_delete", {"title": "Moot Prep"}))
    assert ev_del["status"] == "deleted"

    rem_list = json.loads(ex.run("apple_reminders_list", {}))
    assert rem_list["reminders"][0]["title"] == "Submit AKC"

    rem_new = json.loads(
        ex.run("apple_reminders_create", {"title": "Email Diva Vaid", "due_iso": "2026-12-16T10:00:00"})
    )
    assert rem_new["status"] == "created"

    rem_done = json.loads(ex.run("apple_reminders_complete", {"title": "Email Diva Vaid"}))
    assert rem_done["status"] == "completed"


def test_browser_cdp_timeout_resets_worker_and_reports_nonempty_error(tmp_path: Path, monkeypatch) -> None:
    import concurrent.futures
    import time
    from jarvis.browser_mcp import BrowserController, _safe_page_title
    import jarvis.tools as tools_mod

    ctrl = BrowserController(cdp_url="http://127.0.0.1:9222", headless=True)
    try:
        try:
            ctrl._run(lambda: time.sleep(0.25), timeout=0.05)
            raise AssertionError("Expected TimeoutError")
        except TimeoutError as exc:
            assert "timed out" in str(exc).lower()
            assert ctrl._worker_thread is None

        # Worker recovers cleanly on subsequent call.
        assert ctrl._run(lambda: "recovered", timeout=2.0) == "recovered"
    finally:
        ctrl.close()

    class InternalPage:
        url = "chrome://address-bar-dropdown/"

        def title(self) -> str:
            raise RuntimeError("should not inspect internal chrome:// title")

    assert _safe_page_title(InternalPage()) == "chrome://address-bar-dropdown/"

    ex = tools_mod.ToolExecutor(gmail=None, allow_mac_control=True, config_dir=tmp_path)
    monkeypatch.setattr(ex, "_browser_connect_cdp", lambda _a: (_ for _ in ()).throw(concurrent.futures.TimeoutError()))
    err_payload = json.loads(ex.run("browser_connect_cdp", {}))
    assert err_payload["error"] != ""
    assert "TimeoutError" in err_payload["error"]


def test_type_text_uses_clipboard_paste_and_keycode_fallback(monkeypatch) -> None:
    import sys
    import types
    import jarvis.ui_control as ui_mod
    from jarvis.hands_guard import HandsGuard

    monkeypatch.setattr(HandsGuard, "check_human_active", lambda *_a, **_kw: None)
    monkeypatch.setattr(ui_mod, "_paste_text_via_clipboard", lambda _t: True)
    res_paste = ui_mod.type_text("Hello Electron!", press_return=False)
    assert res_paste["status"] == "typed"
    assert res_paste["method"] == "clipboard_paste"

    posted: list[tuple[int, int]] = []

    class FakeQuartz:
        kCGEventSourceStateHIDSystemState = 0
        kCGEventFlagMaskShift = 0x20000
        kCGEventSourceUserData = 42
        kCGHIDEventTap = 0

        @staticmethod
        def CGEventSourceCreate(_state):
            return object()

        @staticmethod
        def CGEventCreateKeyboardEvent(_src, keycode, is_down):
            return {"keycode": keycode, "down": is_down, "flags": 0}

        @staticmethod
        def CGEventSetFlags(ev, flags):
            ev["flags"] = flags

        @staticmethod
        def CGEventSetIntegerValueField(_ev, _field, _val):
            return None

        @staticmethod
        def CGEventPost(_tap, ev):
            if ev["down"]:
                posted.append((ev["keycode"], ev["flags"]))

    monkeypatch.setitem(sys.modules, "Quartz", FakeQuartz)
    res_keys = ui_mod.type_text("Ab!", press_return=False, method="keystrokes")
    assert res_keys["method"] == "keystrokes"
    assert posted == [
        (ui_mod.KEY_CODES["a"], FakeQuartz.kCGEventFlagMaskShift),
        (ui_mod.KEY_CODES["b"], 0),
        (ui_mod.KEY_CODES["1"], FakeQuartz.kCGEventFlagMaskShift),
    ]


def test_system_prompt_guides_media_and_coordinate_grid() -> None:
    from jarvis.assistant import build_system_prompt

    prompt = build_system_prompt("sir")
    assert "200pt" in prompt
    assert "control_media" in prompt
    assert "Radio" in prompt


def test_preload_site_dependent_modules_prevents_sitecustomize_deadlock(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    (tmp_path / "sitecustomize.py").write_text(
        "\n".join(
            [
                "import threading",
                "from jarvis.app import _preload_site_dependent_modules",
                "_preload_site_dependent_modules()",
                "ev = threading.Event()",
                "err = []",
                "def worker():",
                "    try:",
                "        from playwright.sync_api import sync_playwright",
                "        pw = sync_playwright().start()",
                "        pw.stop()",
                "    except Exception as exc:",
                "        err.append(repr(exc))",
                "    finally:",
                "        ev.set()",
                "threading.Thread(target=worker, daemon=True).start()",
                "if not ev.wait(8.0):",
                "    raise SystemExit('deadlocked')",
                "if err:",
                "    raise SystemExit(err[0])",
            ]
        ),
        encoding="utf-8",
    )
    repo_root = str(Path(__file__).resolve().parents[1])
    venv_site = str(Path(sys.executable).resolve().parents[1] / "lib" / "python3.13" / "site-packages")
    env = dict(os.environ, PYTHONPATH=f"{tmp_path}:{repo_root}:{venv_site}")
    proc = subprocess.run(
        [sys.executable, "-c", "import sys; print('ok')"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert proc.stdout.strip() == "ok"


def test_out_of_bounds_click_rejected_and_fine_grid_and_overlay_autoclear(
    tmp_path: Path, monkeypatch
) -> None:
    import AppKit
    import jarvis.ui_control as ui_mod
    from jarvis.assistant import JarvisAssistant, build_system_prompt
    from jarvis.config import JarvisConfig
    from jarvis.llm import AntigravityCLIClient, LLMResponse, ToolCall
    from jarvis.overlay import SkydiveOverlay

    retina_info = {
        "logical_width": 1440,
        "logical_height": 900,
        "pixel_width": 2880,
        "pixel_height": 1800,
        "backing_scale": 2.0,
        "scale_x": 2.0,
        "scale_y": 2.0,
        "displays": [
            {
                "index": 0,
                "is_primary": True,
                "x": 0.0,
                "y": 0.0,
                "width": 1440.0,
                "height": 900.0,
                "backing_scale": 2.0,
                "pixel_width": 2880,
                "pixel_height": 1800,
            }
        ],
    }
    monkeypatch.setattr(ui_mod, "get_display_info", lambda: retina_info)

    oob_cal = ui_mod.calibrate_coordinates(500, 900, coordinate_space="logical")
    assert oob_cal["in_bounds"] is False
    assert "outside display bounds" in oob_cal["bounds_error"]

    moved_oob = ui_mod.move_cursor_smooth(1440, 400, coordinate_space="logical")
    assert moved_oob["status"] == "rejected_out_of_bounds"
    assert "error" in moved_oob

    clicked_oob = ui_mod.click_at(400, 950, coordinate_space="logical")
    assert clicked_oob["status"] == "rejected_out_of_bounds"
    assert "outside display bounds" in clicked_oob["error"]

    # Create a real blank JPEG and apply 200/100/50pt coordinate grid overlay.
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, 1440, 900, 8, 4, True, False, AppKit.NSCalibratedRGBColorSpace, 0, 0
    )
    jpg_data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypeJPEG, {})
    grid_img = tmp_path / "grid.jpg"
    jpg_data.writeToFile_atomically_(str(grid_img), True)
    before_bytes = grid_img.read_bytes()
    ui_mod._overlay_coordinate_grid(grid_img, 1440, 900, step=200, mid_step=100, minor_step=50)
    assert grid_img.read_bytes() != before_bytes

    assert "AXDockItem" in ui_mod.INTERACTIVE_ROLES
    prompt = build_system_prompt("sir")
    assert "50pt" in prompt
    assert "100pt" in prompt
    assert "app_name='Dock'" in prompt
    assert "click_ui_element" in prompt

    # Verify cyan cursor/overlay auto-clears when an action task finishes in JarvisAssistant.ask().
    overlay = SkydiveOverlay()

    class StubAgy(AntigravityCLIClient):
        def __init__(self) -> None:
            super().__init__()
            self._calls = 0

        def auth_status(self) -> tuple[bool, str]:
            return True, "ok"

        def chat_turn(self, prompt: str, conversation_id: str | None = None, **kwargs: Any) -> LLMResponse:
            self._calls += 1
            if self._calls == 1:
                return LLMResponse(
                    tool_calls=[ToolCall(id="t1", name="get_system_status", arguments={})],
                    conversation_id="c1",
                )
            return LLMResponse(content="Done, sir.", conversation_id="c1")

    cfg = JarvisConfig(config_dir=str(tmp_path), llm_provider="antigravity", watch_screen=False)
    assistant = JarvisAssistant(cfg, agy=StubAgy(), overlay=overlay, gmail=GmailClient(tmp_path / "c.json", tmp_path / "t.json"))
    overlay.show_pointer(400, 400, label="Click")
    assert overlay._state.pointer_visible is True
    reply = assistant.ask("Click the button")
    assert reply == "Done, sir."
    assert overlay._state.pointer_visible is False


def test_live_screen_stream_buffer_and_zero_lag_capture(tmp_path: Path, monkeypatch) -> None:
    import jarvis.live_screen as live_mod
    import jarvis.ui_control as ui_mod

    raw_bgra = bytes([40, 80, 120, 255] * (32 * 24))
    ann_jpg, raw_jpg = live_mod.encode_bgra_to_jpegs(
        raw_bytes=raw_bgra,
        src_width=32,
        src_height=24,
        bytes_per_row=32 * 4,
        target_width=1440,
        target_height=900,
        cursor_xy=(720.0, 450.0),
        draw_grid=True,
    )
    assert ann_jpg.startswith(b"\xff\xd8")
    assert raw_jpg.startswith(b"\xff\xd8")
    assert ann_jpg != raw_jpg

    stream = live_mod.LiveScreenStream(fps=4.0, max_frames=3)
    for i in range(5):
        stream.inject_frame(
            width=1440,
            height=900,
            cursor_x=100.0 + i * 10.0,
            cursor_y=200.0 + i * 5.0,
            jpeg_bytes=ann_jpg,
            raw_jpeg_bytes=raw_jpg,
            source="screencapturekit",
        )
    recent = stream.get_recent_frames(count=5)
    assert len(recent) == 3
    assert [f.seq for f in recent] == [3, 4, 5]
    assert stream.status()["running"] is True
    assert stream.status()["cursor"] == [140.0, 220.0]

    monkeypatch.setattr(ui_mod, "has_screen_capture_permission", lambda: True)
    monkeypatch.setattr(live_mod, "get_shared_screen_stream", lambda: stream)
    monkeypatch.setattr(
        ui_mod,
        "get_display_info",
        lambda: {
            "logical_width": 1440,
            "logical_height": 900,
            "pixel_width": 2880,
            "pixel_height": 1800,
            "backing_scale": 2.0,
            "scale_x": 2.0,
            "scale_y": 2.0,
            "menu_bar_height": 24.0,
            "menu_bar_offset_y": 0.0,
            "displays": [{"index": 0, "is_primary": True, "x": 0.0, "y": 0.0, "width": 1440.0, "height": 900.0}],
        },
    )

    out_path = tmp_path / "screen.jpg"
    cap = ui_mod.capture_screen(out_path)
    assert cap["status"] == "stream_frame"
    assert cap["stream_active"] is True
    assert cap["frame_seq"] == 5
    assert cap["cursor_x"] == 140.0
    assert out_path.read_bytes() == ann_jpg


def test_closed_loop_cursor_verification_and_calibrate_probe(monkeypatch) -> None:
    import sys
    import jarvis.live_screen as live_mod
    import jarvis.ui_control as ui_mod

    class FakeQuartz:
        kCGEventMouseMoved = 5
        kCGMouseButtonLeft = 0
        kCGEventSourceUserData = 42
        kCGHIDEventTap = 0

        pos = [0.0, 0.0]

        @staticmethod
        def CGWarpMouseCursorPosition(pt):
            FakeQuartz.pos = [float(pt[0]), float(pt[1])]

        @staticmethod
        def CGEventCreateMouseEvent(_src, _t, pt, _btn):
            return {"pt": pt}

        @staticmethod
        def CGEventSetIntegerValueField(_ev, _f, _v):
            return None

        @staticmethod
        def CGEventPost(_tap, ev):
            FakeQuartz.pos = [float(ev["pt"][0]), float(ev["pt"][1])]

    monkeypatch.setitem(sys.modules, "Quartz", FakeQuartz)
    monkeypatch.setattr(ui_mod, "get_mouse_position", lambda: (FakeQuartz.pos[0], FakeQuartz.pos[1]))
    monkeypatch.setattr(ui_mod, "is_accessibility_trusted", lambda prompt=False: True)
    monkeypatch.setattr(
        ui_mod,
        "get_display_info",
        lambda: {
            "logical_width": 1440,
            "logical_height": 900,
            "pixel_width": 2880,
            "pixel_height": 1800,
            "backing_scale": 2.0,
            "scale_x": 2.0,
            "scale_y": 2.0,
            "menu_bar_height": 24.0,
            "menu_bar_offset_y": 0.0,
            "displays": [{"index": 0, "is_primary": True, "x": 0.0, "y": 0.0, "width": 1440.0, "height": 900.0}],
        },
    )

    stream = live_mod.LiveScreenStream(fps=4.0)
    stream.inject_frame(width=1440, height=900, cursor_x=500.0, cursor_y=300.0)
    FakeQuartz.pos = [500.0, 300.0]
    ver_ok = live_mod.verify_cursor_convergence(500.0, 300.0, stream=stream, pre_seq=0)
    assert ver_ok["closed_loop_verified"] is True
    assert ver_ok["cursor_error_pt"] == 0.0
    assert ver_ok["live_cursor_error_pt"] == 0.0

    # Simulate physical mouse drift away from target after warp.
    monkeypatch.setattr(ui_mod, "get_mouse_position", lambda: (100.0, 100.0))
    ver_drift = live_mod.verify_cursor_convergence(500.0, 300.0, stream=None)
    assert ver_drift["closed_loop_verified"] is False
    assert ver_drift["cursor_error_pt"] > 100.0

    # Verify calibrate_pointer(probe=True) confirms zero Retina/menu-bar offset.
    monkeypatch.setattr(ui_mod, "get_mouse_position", lambda: (FakeQuartz.pos[0], FakeQuartz.pos[1]))
    monkeypatch.setattr(live_mod, "get_shared_screen_stream", lambda: live_mod.LiveScreenStream())
    report = ui_mod.calibrate_pointer(probe=True)
    assert report["menu_bar_height"] == 24.0
    assert report["menu_bar_offset_y"] == 0.0
    assert report["probe"]["error_pt"] == 0.0
    assert report["probe"]["zero_offset_confirmed"] is True

    bridge = live_mod.GeminiLiveVisionBridge(api_key="")
    assert bridge.start() is False


def test_speaker_voiceprint_and_wake_word_verification(tmp_path: Path) -> None:
    import numpy as np
    from jarvis.voice_security import SpeakerVerifier, WakeWordListener, parse_wake_phrase

    assert parse_wake_phrase("Hey Jarvis, check my emails") == (True, "check my emails")
    assert parse_wake_phrase("Jarvis!") == (True, "")
    assert parse_wake_phrase("I just updated jarvis config") == (False, "")

    t = np.linspace(0.0, 1.0, 16000, endpoint=False, dtype=np.float32)
    owner_clip1 = (
        0.5 * np.sin(2.0 * np.pi * 125.0 * t)
        + 0.3 * np.sin(2.0 * np.pi * 250.0 * t)
        + 0.15 * np.sin(2.0 * np.pi * 375.0 * t)
    ).astype(np.float32)
    owner_clip2 = (
        0.48 * np.sin(2.0 * np.pi * 127.0 * t + 0.3)
        + 0.28 * np.sin(2.0 * np.pi * 254.0 * t)
        + 0.14 * np.sin(2.0 * np.pi * 381.0 * t)
    ).astype(np.float32)
    imposter_clip = (
        0.5 * np.sin(2.0 * np.pi * 290.0 * t)
        + 0.35 * np.sin(2.0 * np.pi * 1450.0 * t)
        + 0.25 * np.sin(2.0 * np.pi * 2600.0 * t)
    ).astype(np.float32)

    profile_path = tmp_path / "voice_profile.json"
    verifier = SpeakerVerifier(profile_path)
    ok, _ = verifier.enroll([owner_clip1], owner_name="Aziz")
    assert ok is True
    assert verifier.is_enrolled is True

    reloaded = SpeakerVerifier(profile_path)
    assert reloaded.is_enrolled is True
    owner_ok, owner_sim = reloaded.verify(owner_clip2, threshold=0.80)
    imp_ok, imp_sim = reloaded.verify(imposter_clip, threshold=0.80)
    assert owner_ok is True
    assert owner_sim > imp_sim
    assert imp_ok is False

    class FakeVoice:
        is_speaking = False

        def transcribe(self, _audio):
            return "Hey Jarvis, open Opera GX"

    orb_events: list[tuple[str, float]] = []
    listener = WakeWordListener(
        voice=FakeVoice(),  # type: ignore[arg-type]
        verifier=reloaded,
        on_wake=lambda _cmd: None,
        is_busy=lambda: False,
        threshold=0.80,
        on_orb_state=lambda st, lvl: orb_events.append((st, lvl)),
    )
    woke, cmd, sim = listener.process_candidate(owner_clip2)
    assert woke is True
    assert cmd == "open Opera GX"
    assert sim >= 0.80

    woke_imp, reason, _ = listener.process_candidate(imposter_clip)
    assert woke_imp is False
    assert reason == "speaker_mismatch"
    assert orb_events[-1][0] == "rejected"


def test_neural_orb_overlay_states_and_tool_feedback(tmp_path: Path) -> None:
    from jarvis.assistant import JarvisAssistant
    from jarvis.config import JarvisConfig
    from jarvis.llm import AntigravityCLIClient, LLMResponse, ToolCall
    from jarvis.overlay import SkydiveOverlay

    overlay = SkydiveOverlay()
    overlay.set_orb_state("listening", 0.72)
    assert overlay._state.orb_state == "listening"
    assert overlay._state.orb_audio_level == 0.72
    overlay.set_orb_visible(False)
    assert overlay._state.orb_visible is False
    overlay.set_orb_visible(True)
    assert overlay._state.orb_visible is True
    overlay.stop_orb()

    observed_states: list[str] = []
    orig_set_orb = overlay.set_orb_state

    def track_orb(st: str, lvl: float | None = None) -> None:
        observed_states.append(st)
        orig_set_orb(st, lvl)

    overlay.set_orb_state = track_orb  # type: ignore[method-assign]

    class ToolAgy(AntigravityCLIClient):
        def __init__(self) -> None:
            super().__init__()
            self._n = 0

        def auth_status(self) -> tuple[bool, str]:
            return True, "ok"

        def chat_turn(self, prompt: str, conversation_id: str | None = None, **kwargs: Any) -> LLMResponse:
            self._n += 1
            if self._n == 1:
                return LLMResponse(
                    tool_calls=[ToolCall(id="t1", name="get_system_status", arguments={})],
                    conversation_id="c1",
                )
            return LLMResponse(content="All clear, sir.", conversation_id="c1")

    cfg = JarvisConfig(config_dir=str(tmp_path), llm_provider="antigravity", watch_screen=False)
    assistant = JarvisAssistant(
        cfg,
        agy=ToolAgy(),
        overlay=overlay,
        gmail=GmailClient(tmp_path / "c.json", tmp_path / "t.json"),
    )
    reply = assistant.ask("Status check")
    assert reply == "All clear, sir."
    assert observed_states == ["tool", "thinking"]


def test_caramel_tts_client_tone_pauses_and_fallback(tmp_path: Path, monkeypatch) -> None:
    import base64
    import sys
    import numpy as np
    from jarvis.caramel_tts import CaramelTTSClient, infer_caramel_tone, split_for_caramel
    from jarvis.voice import VoiceEngine, sanitize_for_speech

    assert sanitize_for_speech("Hold on <p:200> **sir**", preserve_pauses=True) == "Hold on <p:200> sir"
    assert sanitize_for_speech("Hold on <p:200> **sir**", preserve_pauses=False) == "Hold on sir"

    assert infer_caramel_tone("Apologies, permission blocked.") == "serious"
    assert infer_caramel_tone("Let me check your inbox.") == "thinking"
    assert infer_caramel_tone("Done, sir.") == "happy"
    assert infer_caramel_tone("The time is 4 PM.") == "normal"
    assert infer_caramel_tone("Anything", default_tone="excited") == "excited"

    parts = split_for_caramel("First sentence is short. Second sentence is also short. Third sentence is a much longer sentence that crosses the length budget cleanly.")
    assert len(parts) == 2

    # Fake minimal Caramel layout to test JSON-line streaming protocol without loading 2.4GB weights.
    cdir = tmp_path / "caramel"
    wdir = cdir / "weights"
    wdir.mkdir(parents=True)
    (cdir / "caramel.py").write_text("# stub\n", encoding="utf-8")
    for fn in ("config.json", "tokenizer.json", "model.safetensors", "vocoder.safetensors", "voices.safetensors"):
        (wdir / fn).write_text("ok", encoding="utf-8")

    fake_worker = tmp_path / "fake_worker.py"
    pcm_sample = np.array([0.1, -0.2, 0.3, -0.1], dtype=np.float32)
    b64_sample = base64.b64encode(pcm_sample.tobytes()).decode("ascii")
    fake_worker.write_text(
        "\n".join(
            [
                "import json, sys",
                "print(json.dumps({'event': 'ready', 'voices': ['caramel-2-male']}), flush=True)",
                "for line in sys.stdin:",
                "    req = json.loads(line)",
                "    if req.get('cmd') == 'shutdown':",
                "        print(json.dumps({'id': req.get('id'), 'event': 'bye'}), flush=True)",
                "        break",
                f"    print(json.dumps({{'id': req['id'], 'event': 'chunk', 'sr': 48000, 'b64': {b64_sample!r}}}), flush=True)",
                "    print(json.dumps({'id': req['id'], 'event': 'done', 'duration': 0.1}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )

    client = CaramelTTSClient(caramel_dir=cdir, weights_dir=wdir, python_bin=Path(sys.executable))
    client._worker_script = fake_worker
    assert client.is_installed() is True
    got = list(client.stream_chunks("All systems nominal, sir.", voice="caramel-2-male", style="happy"))
    assert len(got) == 1
    assert got[0][0] == 48000
    assert np.allclose(got[0][1], pcm_sample)
    assert client.is_loaded is True
    client.unload()
    assert client.is_loaded is False

    # Hindi text should gracefully fall back from Caramel to Edge/macOS say.
    ve = VoiceEngine(tts_engine="caramel")
    called_fallback = []
    monkeypatch.setattr(ve, "_speak_neural_pipelined", lambda txt: called_fallback.append(txt) or True)
    ve.speak("नमस्ते सर", wait=True)
    assert called_fallback == ["नमस्ते सर"]
