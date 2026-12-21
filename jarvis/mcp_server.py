"""Built-in stdio MCP server (`jarvis --mcp`) inspired by DeskDive & Dive Makeup.

Lets Claude Code, Codex, Cursor, OpenCode, or Antigravity drive J.A.R.V.I.S.'s desktop
vision, numbered control overlay, window tiling, and automation tools directly over stdio.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from jarvis.config import JarvisConfig, load_config
from jarvis.gmail_client import GmailClient
from jarvis.tools import ToolExecutor


def create_jarvis_mcp_server(cfg: JarvisConfig | None = None):
    """Build an MCPServer exposing J.A.R.V.I.S desktop control & overlay tools."""
    from mcp.server.mcpserver import MCPServer

    active_cfg = cfg or load_config()
    gmail = GmailClient(active_cfg.credentials_file, active_cfg.token_file)
    executor = ToolExecutor(
        gmail=gmail,
        allow_mac_control=active_cfg.allow_mac_control,
        config_dir=active_cfg.dir_path,
        cursor_speed=active_cfg.cursor_speed,
        cdp_url=active_cfg.cdp_url,
        browser_headless=active_cfg.browser_headless,
        execution_mode=getattr(active_cfg, "execution_mode", "full_auto"),
    )
    mcp = MCPServer("jarvis-desktop")

    @mcp.tool()
    def desktop_observe(include_ui_tree: bool = True) -> str:
        """Capture the current screen state and visible UI controls."""
        return executor.run("see_screen", {"include_ui_tree": include_ui_tree})

    @mcp.tool()
    def desktop_click(x: float, y: float, button: str = "left", clicks: int = 1) -> str:
        """Click calibrated logical coordinates on screen (respects execution_mode & Hands Guard)."""
        return executor.run("click_at", {"x": x, "y": y, "button": button, "clicks": clicks, "coordinate_space": "logical"})

    @mcp.tool()
    def desktop_click_element(query: str, app_name: str = "") -> str:
        """Click a native UI element by its Accessibility/UI Automation name."""
        return executor.run("click_ui_element", {"query": query, "app_name": app_name})

    @mcp.tool()
    def desktop_type(text: str, press_return: bool = False) -> str:
        """Type text into the focused field (aborts automatically if focus shifts)."""
        return executor.run("type_text", {"text": text, "press_return": press_return})

    @mcp.tool()
    def desktop_scroll(direction: str = "down", amount: int = 8) -> str:
        """Scroll the active screen view."""
        return executor.run("scroll_screen", {"direction": direction, "amount": amount})

    @mcp.tool()
    def desktop_arrange_window(position: str = "left_half", app_name: str = "") -> str:
        """Tile/reposition a window (left_half, right_half, maximize, center, etc.)."""
        return executor.run("arrange_window", {"position": position, "app_name": app_name})

    @mcp.tool()
    def overlay_show_numbers(max_elements: int = 24) -> str:
        """Index visible controls with numbers (1..N) for deterministic clicking."""
        return executor.run("show_numbers", {"max_elements": max_elements})

    @mcp.tool()
    def overlay_click_number(number: int) -> str:
        """Click a control previously indexed by overlay_show_numbers."""
        return executor.run("click_number", {"number": number})

    @mcp.tool()
    def session_stop() -> str:
        """Immediately abort active JARVIS desktop actions."""
        executor.abort_all()
        return json.dumps({"status": "stopped"})

    @mcp.tool()
    def session_status() -> str:
        """Return JARVIS platform, execution mode, and system status."""
        return executor.run("get_system_status", {})

    return mcp


def run_mcp_stdio(cfg: JarvisConfig | None = None) -> int:
    """Run the J.A.R.V.I.S. MCP server over stdio."""
    try:
        server = create_jarvis_mcp_server(cfg)
        server.run(transport="stdio")
        return 0
    except Exception as exc:
        print(f"MCP server error: {exc}", file=sys.stderr)
        return 1
