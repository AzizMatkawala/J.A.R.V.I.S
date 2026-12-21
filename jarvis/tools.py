"""Tool schemas and Mac/Gmail action handlers exposed to JARVIS."""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import numpy as np

from jarvis.apple_pim import (
    complete_reminder,
    create_event,
    create_reminder,
    delete_event,
    list_events,
    list_reminders,
)
from jarvis.background import BackgroundManager
from jarvis.browser_mcp import (
    DEFAULT_CDP_URL,
    BrowserController,
    get_shared_browser_controller,
)
from jarvis.gmail_client import GmailClient, GmailNotConfiguredError
from jarvis.lanes import classify_tool_lane
from jarvis.ledger import DailyLedger
from jarvis.mcp_bridge import MCPClientBridge
from jarvis.memory import MemoryStore
from jarvis.system_audio import SystemAudioCapture
from jarvis.uk_legal import (
    bailii_lookup,
    read_caselaw,
    read_legislation,
    search_caselaw,
    search_legislation,
)
from jarvis.web_scraper import scrape_webpage
from jarvis.workflows import WorkflowStore
from jarvis.ui_control import (
    arrange_window,
    calibrate_coordinates,
    calibrate_pointer,
    capture_screen,
    click_at,
    click_ui_element,
    drag_mouse,
    get_display_info,
    get_frontmost_ui_elements,
    is_accessibility_trusted,
    move_cursor_smooth,
    press_key,
    scroll_screen,
    type_in_ui_element,
    type_text,
)

if TYPE_CHECKING:
    from jarvis.overlay import SkydiveOverlay
    from jarvis.voice import VoiceEngine

DANGEROUS_COMMAND_PATTERNS = (
    r"\bsudo\b",
    r"\brm\s+-[a-zA-Z]*[rR][a-zA-Z]*\s+(/|/\*|~|\$HOME/?)\s*($|;|\||&)",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\b(shutdown|reboot|halt)\b",
    r":\(\)\s*\{\s*:\|\:&\s*\};:",
    r"\bdiskutil\s+erase",
)

PROTECTED_TRASH_PATHS = {
    Path("/"),
    Path("/System"),
    Path("/Applications"),
    Path("/Users"),
    Path.home(),
    Path.home() / ".jarvis",
}

READ_ONLY_BLOCKED_TOOLS = frozenset({
    "click_at",
    "move_cursor",
    "drag_mouse",
    "press_key",
    "type_text",
    "scroll_screen",
    "auto_scroll_reels",
    "click_ui_element",
    "type_in_ui_element",
    "click_number",
    "arrange_window",
    "open_application",
    "quit_application",
    "set_volume",
    "toggle_dark_mode",
    "sleep_display",
    "trash_path",
    "run_shell_command",
    "run_shortcut",
    "control_media",
    "draft_email",
    "browser_click",
    "browser_type",
    "browser_select_option",
    "browser_press_key",
    "browser_scroll",
    "apple_calendar_create",
    "apple_calendar_delete",
    "apple_reminders_create",
    "apple_reminders_complete",
})

ASK_FIRST_TOOLS = frozenset({
    "trash_path",
    "run_shell_command",
    "quit_application",
    "draft_email",
    "sleep_display",
})

_COORD_SPACE_PROPS: dict[str, Any] = {
    "coordinate_space": {
        "type": "string",
        "description": "Coordinate unit: 'auto' (default, converts Retina physical pixels automatically), 'logical', 'pixels', 'normalized', or 'normalized_1000'.",
    },
    "image_width": {
        "type": "number",
        "description": "Optional source screenshot width if coordinates came from an external image.",
    },
    "image_height": {
        "type": "number",
        "description": "Optional source screenshot height if coordinates came from an external image.",
    },
}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_latest_emails",
            "description": "Fetch the user's latest Gmail messages or search Gmail.",
            "parameters": {
                "type": "object",
                "properties": {
                    "max_results": {
                        "type": "integer",
                        "description": "How many emails to return (1-15, default 5).",
                    },
                    "unread_only": {
                        "type": "boolean",
                        "description": "If true, return only unread emails.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Optional Gmail search query (e.g. 'from:boss' or 'flight').",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_email",
            "description": "Read the full body of a specific email by its message ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "string",
                        "description": "The Gmail message ID returned by get_latest_emails.",
                    }
                },
                "required": ["message_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draft_email",
            "description": "Create a Gmail draft email for the user to review before sending.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient email address."},
                    "subject": {"type": "string", "description": "Email subject line."},
                    "body": {"type": "string", "description": "Email plain-text body."},
                },
                "required": ["to", "subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_system_status",
            "description": "Get local time, battery, CPU load, disk free space, and running apps on this Mac.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_application",
            "description": "Open a macOS application by name (e.g. Safari, Mail, Spotify, Antigravity, Notes).",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "Name of the macOS application to launch.",
                    }
                },
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "quit_application",
            "description": "Quit a running macOS application gracefully by name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "Name of the macOS application to quit.",
                    }
                },
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "Open an http/https URL in the default browser.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full https:// or http:// URL."}
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_volume",
            "description": "Set macOS speaker output volume from 0 to 100.",
            "parameters": {
                "type": "object",
                "properties": {
                    "level": {
                        "type": "integer",
                        "description": "Volume percentage between 0 and 100.",
                    }
                },
                "required": ["level"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_clipboard",
            "description": "Read the current plain text from the macOS clipboard.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_clipboard",
            "description": "Copy plain text to the macOS clipboard.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to copy to clipboard."}
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "toggle_dark_mode",
            "description": "Toggle macOS Dark Mode on or off.",
            "parameters": {
                "type": "object",
                "properties": {
                    "enabled": {
                        "type": "boolean",
                        "description": "Optional true/false; omit to toggle current state.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sleep_display",
            "description": "Put the Mac screen to sleep immediately.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trash_path",
            "description": "Safely move a file or folder to the macOS Trash (prefer this over rm).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Absolute or ~-prefixed path to move to Trash.",
                    }
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_shell_command",
            "description": (
                "Run a macOS zsh command to inspect files, manage background launch agents, "
                "check processes, or perform requested Mac tasks (sudo and destructive root wipes are blocked)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Shell command to execute in the user's home directory.",
                    }
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_key",
            "description": "Press a keyboard key or shortcut (e.g. 'down', 'up', 'space', 'right', 'k', or cmd+w). Requires Accessibility permission.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Key name such as 'down', 'up', 'left', 'right', 'space', 'return', 'escape', 'tab', or a-z.",
                    },
                    "modifiers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional modifiers like ['command'], ['shift'], ['option'], ['control'].",
                    },
                },
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_text",
            "description": "Type text into the currently focused field/app. Requires Accessibility permission.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to type."},
                    "press_return": {
                        "type": "boolean",
                        "description": "Optional true to press Return/Enter after typing.",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scroll_screen",
            "description": "Scroll the active window up, down, left, or right. Requires Accessibility permission.",
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {
                        "type": "string",
                        "description": "'down', 'up', 'left', or 'right' (default 'down').",
                    },
                    "amount": {
                        "type": "integer",
                        "description": "Scroll lines (1-50, default 8).",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "auto_scroll_reels",
            "description": (
                "Start or stop automatic scrolling through Reels, Shorts, or TikToks at a chosen interval in seconds."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "'start' or 'stop'.",
                    },
                    "interval_seconds": {
                        "type": "number",
                        "description": "Seconds between each reel advance (default 15, min 3).",
                    },
                    "mode": {
                        "type": "string",
                        "description": "'down_arrow' (default, works in Instagram/YouTube/TikTok web) or 'scroll'.",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "see_screen",
            "description": (
                "Capture the live macOS screen (scaled 1:1 to logical screen coordinates) and read "
                "interactive UI elements from the frontmost window. Use view_file on screenshot_path to inspect pixels."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "include_ui_tree": {
                        "type": "boolean",
                        "description": "Whether to include clickable UI elements with center coordinates (default true).",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "point_at",
            "description": "Guidance mode: point JARVIS's glowing cyan reticle and label at (x, y) on screen without clicking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "Screen X coordinate."},
                    "y": {"type": "number", "description": "Screen Y coordinate."},
                    "label": {"type": "string", "description": "Optional short callout label."},
                    "duration": {"type": "number", "description": "Seconds before clearing (default 6)."},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "highlight_box",
            "description": "Guidance mode: draw a glowing cyan box and label around a UI region on screen.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "width": {"type": "number"},
                    "height": {"type": "number"},
                    "label": {"type": "string"},
                    "duration": {"type": "number", "description": "Seconds before clearing (default 6)."},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["x", "y", "width", "height"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clear_overlay",
            "description": "Clear any JARVIS pointer or highlight annotations on screen.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_cursor",
            "description": "Smoothly move JARVIS's pointer and mouse cursor to Retina-calibrated (x, y).",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "label": {"type": "string", "description": "Optional label shown beside pointer."},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_at",
            "description": "Smoothly move JARVIS's pointer to Retina-calibrated (x, y) and click (left, right, or double-click).",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "button": {"type": "string", "description": "'left' (default) or 'right'."},
                    "clicks": {"type": "integer", "description": "1 for single-click (default), 2 for double-click."},
                    "label": {"type": "string", "description": "Optional short label of what is being clicked."},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "drag_mouse",
            "description": "Drag with left mouse button from Retina-calibrated (from_x, from_y) to (to_x, to_y).",
            "parameters": {
                "type": "object",
                "properties": {
                    "from_x": {"type": "number"},
                    "from_y": {"type": "number"},
                    "to_x": {"type": "number"},
                    "to_y": {"type": "number"},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["from_x", "from_y", "to_x", "to_y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calibrate_pointer",
            "description": "Inspect macOS Retina display scaling (logical points vs backing pixels) and optionally verify pointer accuracy.",
            "parameters": {
                "type": "object",
                "properties": {
                    "probe": {
                        "type": "boolean",
                        "description": "If true and Accessibility is active, test Quartz cursor readback accuracy and restore position.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_circle",
            "description": "Guidance mode: draw a glowing cyan circle on screen around (x, y) with optional label.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "radius": {"type": "number", "description": "Radius in pixels (default 36)."},
                    "label": {"type": "string"},
                    "duration": {"type": "number", "description": "Seconds before clearing (default 6)."},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_arrow",
            "description": "Guidance mode: draw a glowing arrow from (x1, y1) to (x2, y2) pointing at a UI element.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x1": {"type": "number"},
                    "y1": {"type": "number"},
                    "x2": {"type": "number"},
                    "y2": {"type": "number"},
                    "label": {"type": "string"},
                    "duration": {"type": "number", "description": "Seconds before clearing (default 6)."},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["x1", "y1", "x2", "y2"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_note",
            "description": "Guidance mode: place a floating text note on screen at (x, y).",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "text": {"type": "string"},
                    "duration": {"type": "number", "description": "Seconds before clearing (default 8)."},
                    **_COORD_SPACE_PROPS,
                },
                "required": ["x", "y", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_sketch",
            "description": "Guidance mode: draw a polyline/sketch across [[x, y], ...] coordinates on screen.",
            "parameters": {
                "type": "object",
                "properties": {
                    "points": {
                        "type": "array",
                        "items": {"type": "array", "items": {"type": "number"}},
                    },
                    "label": {"type": "string"},
                    "duration": {"type": "number"},
                },
                "required": ["points"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "listen_to_mac_audio",
            "description": (
                "Listen to and transcribe audio currently playing on the Mac speakers (YouTube, Reels, Spotify, calls)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "seconds": {
                        "type": "number",
                        "description": "Duration in seconds to listen (1.5-20, default 6).",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Save a durable user preference or fact to persistent JARVIS memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Short snake_case key (e.g. 'preferred_mail_app')."},
                    "value": {"type": "string", "description": "Value to remember."},
                },
                "required": ["key", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_memories",
            "description": "List all saved user memories and custom instructions.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_ui_elements",
            "description": "List interactive UI buttons, links, tabs, and inputs from the frontmost or named app.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filter_text": {
                        "type": "string",
                        "description": "Optional text filter (e.g. 'Play', 'Cart', 'Search').",
                    },
                    "role": {
                        "type": "string",
                        "description": "Optional role filter (e.g. 'Button', 'Link', 'TextField', 'MenuItem').",
                    },
                    "app_name": {
                        "type": "string",
                        "description": "Optional running app name to inspect.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_ui_element",
            "description": (
                "Click or press a UI button, link, tab, or menu item directly by its visible name/label "
                "using macOS Accessibility instead of guessing coordinates."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Button/link/element name or label (e.g. 'Add to Cart', 'Play', 'Compose').",
                    },
                    "role": {
                        "type": "string",
                        "description": "Optional role hint ('Button', 'Link', 'Tab', 'MenuItem').",
                    },
                    "app_name": {
                        "type": "string",
                        "description": "Optional app name to activate and search.",
                    },
                    "double_click": {
                        "type": "boolean",
                        "description": "Set true to double-click instead of single press.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_in_ui_element",
            "description": (
                "Find an input/search field by name or placeholder (e.g. 'Search', 'To', 'Address'), focus it, and type text."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Field name or placeholder (e.g. 'Search', 'Subject').",
                    },
                    "text": {"type": "string", "description": "Text to type."},
                    "app_name": {"type": "string", "description": "Optional app name."},
                    "press_return": {
                        "type": "boolean",
                        "description": "Optional true to press Return after typing.",
                    },
                    "clear_first": {
                        "type": "boolean",
                        "description": "Clear existing text first (default true).",
                    },
                },
                "required": ["query", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forget_memory",
            "description": "Delete a saved memory entry by key or life event ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"}
                },
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_life_event",
            "description": "Record something happening in the user's life, ongoing goals, projects, or mood to persistent timeline memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Concise description of the event or update."},
                    "category": {"type": "string", "description": "Optional category (e.g. 'work', 'study', 'health', 'life', 'project')."},
                },
                "required": ["summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": "Search JARVIS's persistent preferences, life events, and past conversation history.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords to search (or empty for recent memories)."}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_background_task",
            "description": "Start a long-running shell task in the background and notify the user automatically when it finishes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short human-readable task name."},
                    "command": {"type": "string", "description": "Shell command to run in the background."},
                },
                "required": ["name", "command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_reminder",
            "description": "Set a timer or reminder that notifies and speaks to the user after delay_seconds.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Reminder message."},
                    "delay_seconds": {"type": "number", "description": "Delay in seconds (e.g. 300 for 5 minutes)."},
                },
                "required": ["message", "delay_seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_background_tasks",
            "description": "Check status and output of running or completed background tasks and reminders.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_background_task",
            "description": "Cancel a running background task or scheduled reminder by its task_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"}
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_shortcuts",
            "description": "List all macOS Shortcuts available on this Mac.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_shortcut",
            "description": "Run a macOS Shortcut by name (with optional text input).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Shortcut name (fuzzy matched against available shortcuts)."},
                    "input_text": {"type": "string", "description": "Optional text input to pass to the shortcut."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "control_media",
            "description": (
                "Direct media playback control for Apple Music and Spotify: play, pause, play_pause, "
                "next, previous, play_playlist, play_track, list_playlists, or now_playing (verifies playback state)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "'play', 'pause', 'play_pause', 'next', 'previous', 'play_playlist', 'play_track', 'list_playlists', or 'now_playing'.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Playlist or track/artist name for 'play_playlist' or 'play_track'.",
                    },
                    "app": {
                        "type": "string",
                        "description": "'auto' (default), 'music', or 'spotify'.",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_navigate",
            "description": "Playwright DOM: navigate the connected browser tab (or open a new tab) to an http/https URL.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full https:// or http:// URL."},
                    "new_tab": {"type": "boolean", "description": "Open in a new tab (default false)."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_tabs",
            "description": "Playwright DOM: list, switch, open, or close browser tabs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "'list' (default), 'switch', 'new', or 'close'."},
                    "index": {"type": "integer", "description": "Zero-based tab index for switch/close."},
                    "url": {"type": "string", "description": "Optional URL when action='new'."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_snapshot",
            "description": "Playwright DOM: inspect live web DOM elements returning refs (e1, e2...), ARIA roles, labels, selectors, and screen rects.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filter_text": {"type": "string", "description": "Filter elements by visible text, label, placeholder, or URL."},
                    "role": {"type": "string", "description": "Optional ARIA role filter (e.g. 'button', 'link', 'textbox')."},
                    "max_elements": {"type": "integer", "description": "Maximum elements to return (default 60)."},
                    "include_text": {"type": "boolean", "description": "Include visible page text summary (default true)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Playwright DOM: click a web DOM element directly by snapshot ref (e.g. 'e1'), CSS selector, visible text, or ARIA role+target.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Visible text, ARIA name, placeholder, or ref like 'e1'."},
                    "selector": {"type": "string", "description": "Optional CSS or Playwright selector."},
                    "ref": {"type": "string", "description": "Optional snapshot ref from browser_snapshot (e.g. 'e3')."},
                    "role": {"type": "string", "description": "Optional ARIA role ('button', 'link', 'tab', 'checkbox')."},
                    "button": {"type": "string", "description": "'left' (default) or 'right'."},
                    "double_click": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_type",
            "description": "Playwright DOM: focus and fill/type text directly into a web input, search box, or textarea.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to enter."},
                    "target": {"type": "string", "description": "Label, placeholder, visible name, or ref."},
                    "selector": {"type": "string", "description": "Optional CSS selector."},
                    "ref": {"type": "string", "description": "Optional snapshot ref (e.g. 'e2')."},
                    "role": {"type": "string"},
                    "clear_first": {"type": "boolean", "description": "Clear existing value first (default true)."},
                    "press_return": {"type": "boolean", "description": "Press Enter after typing (default false)."},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_select_option",
            "description": "Playwright DOM: select an option in a <select> dropdown by label or value.",
            "parameters": {
                "type": "object",
                "properties": {
                    "value": {"type": "string"},
                    "target": {"type": "string"},
                    "selector": {"type": "string"},
                    "ref": {"type": "string"},
                },
                "required": ["value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_press_key",
            "description": "Playwright DOM: press a key (e.g. 'Enter', 'Escape', 'Tab', 'ArrowDown') inside the web page.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "target": {"type": "string"},
                    "selector": {"type": "string"},
                    "ref": {"type": "string"},
                },
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_scroll",
            "description": "Playwright DOM: scroll the active web page ('down', 'up', 'left', 'right').",
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string"},
                    "amount": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_eval",
            "description": "Playwright DOM: evaluate JavaScript on the active web page DOM.",
            "parameters": {
                "type": "object",
                "properties": {
                    "script": {"type": "string", "description": "JavaScript expression or statements to evaluate."},
                },
                "required": ["script"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_screenshot",
            "description": "Playwright DOM: capture a 1:1 CSS-pixel screenshot of the browser viewport.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "full_page": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_connect_cdp",
            "description": "Attach Playwright to a running browser exposing Chrome DevTools Protocol (default http://127.0.0.1:9222).",
            "parameters": {
                "type": "object",
                "properties": {
                    "cdp_url": {"type": "string", "description": "CDP endpoint URL such as http://127.0.0.1:9222."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_mcp_servers",
            "description": "List configured MCP servers (e.g. playwright, chrome-devtools) connected to JARVIS/Antigravity.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_mcp_tools",
            "description": "Discover tools exposed by a configured MCP server.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_name": {"type": "string", "description": "Configured MCP server name (e.g. 'playwright')."},
                },
                "required": ["server_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "call_mcp_tool",
            "description": "Invoke any tool on a configured stdio or HTTP MCP server.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_name": {"type": "string"},
                    "tool_name": {"type": "string"},
                    "arguments": {"type": "object", "description": "JSON object of tool arguments."},
                },
                "required": ["server_name", "tool_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scrape_webpage",
            "description": "Scrapling: fetch a URL with TLS impersonation or StealthyFetcher and extract clean Markdown, CSS matches, or live prices.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full https:// or http:// URL."},
                    "selector": {"type": "string", "description": "Optional CSS selector to extract specific items."},
                    "extract_prices": {"type": "boolean", "description": "Set true to extract structured currency prices & context."},
                    "stealth": {"type": "boolean", "description": "Use headless Patchright stealth browser fetcher if HTTP needs JS/anti-bot."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "uk_legal_search",
            "description": "Search UK statutes/SIs on legislation.gov.uk or UK judgments on Find Case Law.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Act title, citation, or legal search query."},
                    "source": {"type": "string", "description": "'legislation' (statutes/SIs) or 'caselaw' (judgments, default 'caselaw')."},
                    "court": {"type": "string", "description": "Optional court slug filter for caselaw (e.g. 'uksc', 'ewca', 'ewhc')."},
                    "year": {"type": "integer", "description": "Optional year filter for legislation."},
                    "max_results": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "uk_legislation_read",
            "description": "Fetch structured statutory text for a UK Act or section from legislation.gov.uk XML.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Act path (e.g. 'ukpga/2015/15'), URL, or Act title."},
                    "section": {"type": "string", "description": "Optional section number (e.g. '9')."},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "uk_caselaw_read",
            "description": "Read structured paragraphs of a UK judgment from National Archives Find Case Law (or resolve BAILII fallback).",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Neutral citation (e.g. '[2026] EWHC 2355 (Comm)'), slug, URL, or case name."},
                    "paragraph": {"type": "string", "description": "Optional specific paragraph number to extract."},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bailii_lookup",
            "description": "Resolve canonical BAILII URLs by UK neutral citation and cross-check Find Case Law availability.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Neutral citation or case name (e.g. '[2020] UKSC 42')."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apple_calendar_list",
            "description": "List upcoming macOS Apple Calendar events within a date range.",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "Days ahead from today (default 7)."},
                    "calendar_name": {"type": "string", "description": "Optional calendar filter (e.g. 'Calendar', 'Home', 'Work')."},
                    "start_iso": {"type": "string", "description": "Optional ISO start date/datetime."},
                    "end_iso": {"type": "string", "description": "Optional ISO end date/datetime."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apple_calendar_create",
            "description": "Create an event in macOS Apple Calendar.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "start_iso": {"type": "string", "description": "ISO-8601 start (e.g. '2026-12-16T14:15:00' or '2026-12-16')."},
                    "end_iso": {"type": "string", "description": "Optional ISO-8601 end (defaults +1 hour)."},
                    "calendar_name": {"type": "string", "description": "Target calendar name (default 'Calendar')."},
                    "location": {"type": "string"},
                    "notes": {"type": "string"},
                    "all_day": {"type": "boolean"},
                },
                "required": ["title", "start_iso"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apple_calendar_delete",
            "description": "Delete a matching macOS Apple Calendar event by title (and optional date).",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "start_iso": {"type": "string"},
                    "calendar_name": {"type": "string"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apple_reminders_list",
            "description": "List open (or all) items from macOS Apple Reminders.",
            "parameters": {
                "type": "object",
                "properties": {
                    "list_name": {"type": "string", "description": "Optional Reminders list filter."},
                    "include_completed": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apple_reminders_create",
            "description": "Create a reminder in macOS Apple Reminders with optional due date and notes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "list_name": {"type": "string", "description": "Target list (default 'Reminders')."},
                    "due_iso": {"type": "string", "description": "Optional ISO due date/datetime."},
                    "notes": {"type": "string"},
                    "priority": {"type": "integer", "description": "0 (none), 1 (high), 5 (medium), 9 (low)."},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apple_reminders_complete",
            "description": "Mark an open Apple Reminder as completed by title match.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "list_name": {"type": "string"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "arrange_window",
            "description": "Tile or reposition an app window on screen using Accessibility and verify resulting bounds.",
            "parameters": {
                "type": "object",
                "properties": {
                    "position": {
                        "type": "string",
                        "description": "left_half, right_half, top_half, bottom_half, maximize, center, top_left, top_right, bottom_left, or bottom_right.",
                    },
                    "app_name": {
                        "type": "string",
                        "description": "Optional macOS app name (defaults to frontmost window).",
                    },
                },
                "required": ["position"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_numbers",
            "description": "Overlay numbered badges (1..N) on visible interactive UI controls so the user or agent can click them deterministically via click_number.",
            "parameters": {
                "type": "object",
                "properties": {
                    "max_elements": {
                        "type": "integer",
                        "description": "Maximum number of controls to label (default 24, max 60).",
                    },
                    "app_name": {
                        "type": "string",
                        "description": "Optional app name to index (defaults to frontmost app).",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_number",
            "description": "Click a control previously indexed by show_numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "number": {
                        "type": "integer",
                        "description": "Badge number displayed on screen.",
                    },
                },
                "required": ["number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "hide_numbers",
            "description": "Clear numbered control badges from the overlay.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_workflow",
            "description": "Save a named reusable sequence of JARVIS tool calls under ~/.jarvis/workflows.json.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short workflow name (e.g. 'morning')."},
                    "steps": {
                        "type": "array",
                        "description": "List of {tool, args} objects to run in sequence.",
                    },
                },
                "required": ["name", "steps"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_workflow",
            "description": "Execute a previously saved named workflow.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Workflow name to run."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_workflows",
            "description": "List all saved reusable workflows.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_workflow",
            "description": "Delete a saved workflow by name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Workflow name to delete."},
                },
                "required": ["name"],
            },
        },
    },
]


def is_command_blocked(command: str) -> str | None:
    """Return a reason string if a shell command matches a dangerous pattern."""
    stripped = command.strip()
    if not stripped:
        return "Command cannot be empty."
    for pattern in DANGEROUS_COMMAND_PATTERNS:
        if re.search(pattern, stripped):
            return "Blocked potentially destructive or privileged command for safety."
    return None


_TOOL_SCHEMA_INDEX: dict[str, dict[str, Any]] = {
    item["function"]["name"]: item["function"].get("parameters", {})
    for item in TOOL_SCHEMAS
    if "function" in item and "name" in item["function"]
}


def validate_tool_arguments(tool_name: str, arguments: Any) -> str | None:
    """Validate required fields and basic JSON types before executing a tool call."""
    if not isinstance(arguments, dict):
        return f"Arguments for '{tool_name}' must be a JSON object."
    params = _TOOL_SCHEMA_INDEX.get(tool_name)
    if not params:
        return None
    for req_key in params.get("required") or ():
        if req_key not in arguments or arguments[req_key] is None or (
            isinstance(arguments[req_key], str) and not arguments[req_key].strip()
        ):
            return f"Missing required parameter '{req_key}' for tool '{tool_name}'."
    props = params.get("properties") or {}
    for key, val in arguments.items():
        if key not in props or val is None:
            continue
        expected = props[key].get("type")
        if expected == "integer" and (isinstance(val, bool) or not isinstance(val, int)):
            try:
                if isinstance(val, str):
                    int(val)
                else:
                    return f"Parameter '{key}' for '{tool_name}' must be an integer."
            except ValueError:
                return f"Parameter '{key}' for '{tool_name}' must be an integer."
        elif expected == "boolean" and not isinstance(val, bool):
            return f"Parameter '{key}' for '{tool_name}' must be a boolean."
        elif expected == "array" and not isinstance(val, list):
            return f"Parameter '{key}' for '{tool_name}' must be an array."
        elif expected == "object" and not isinstance(val, dict):
            return f"Parameter '{key}' for '{tool_name}' must be an object."
    return None


class ToolExecutor:
    """Executes safe local Mac and Gmail actions on behalf of JARVIS."""

    def __init__(
        self,
        gmail: GmailClient,
        allow_mac_control: bool = True,
        config_dir: Path | None = None,
        overlay: SkydiveOverlay | None = None,
        cursor_speed: str = "normal",
        click_offset_x: float = 0.0,
        click_offset_y: float = 0.0,
        cdp_url: str = DEFAULT_CDP_URL,
        browser_headless: bool = False,
        browser: BrowserController | None = None,
        mcp_bridge: MCPClientBridge | None = None,
        memory: MemoryStore | None = None,
        system_audio: SystemAudioCapture | None = None,
        voice: VoiceEngine | None = None,
        background: BackgroundManager | None = None,
        ledger: DailyLedger | None = None,
        execution_mode: str = "full_auto",
        confirm_callback: Callable[[str, dict[str, Any]], bool] | None = None,
        workflows: WorkflowStore | None = None,
    ) -> None:
        self.gmail = gmail
        self.allow_mac_control = allow_mac_control
        self.execution_mode = execution_mode if execution_mode in ("full_auto", "ask_first", "read_only") else "full_auto"
        self.confirm_callback = confirm_callback
        self.config_dir = config_dir or (Path.home() / ".jarvis")
        self.screen_path = self.config_dir / "screen.jpg"
        self.overlay = overlay
        self.cursor_speed = cursor_speed
        self.click_offset_x = float(click_offset_x)
        self.click_offset_y = float(click_offset_y)
        self.cdp_url = cdp_url
        self.browser_headless = browser_headless
        self._browser = browser
        self.mcp_bridge = mcp_bridge or MCPClientBridge()
        self.memory = memory or MemoryStore(
            self.config_dir / "memory.json",
            self.config_dir / "instructions.txt",
        )
        self.system_audio = system_audio or SystemAudioCapture()
        self.voice = voice
        self.background = background or BackgroundManager()
        self.ledger = ledger or DailyLedger(self.config_dir / "ledger")
        self.workflows = workflows or WorkflowStore(self.config_dir / "workflows.json")
        self._number_map: dict[int, dict[str, Any]] = {}
        self.abort_event = threading.Event()
        self.is_ui_busy = False
        self._reels_lock = threading.Lock()
        self._reels_stop: threading.Event | None = None
        self._reels_thread: threading.Thread | None = None

    def _get_browser(self) -> BrowserController:
        if self._browser is None:
            self._browser = get_shared_browser_controller(
                cdp_url=self.cdp_url,
                headless=self.browser_headless,
            )
        return self._browser

    def close_browser(self) -> None:
        """Close the attached Playwright browser handle if initialized."""
        if self._browser is not None:
            self._browser.close()

    def _calibrate_xy(self, x: Any, y: Any, args: dict[str, Any]) -> dict[str, Any]:
        return calibrate_coordinates(
            float(x),
            float(y),
            coordinate_space=str(args.get("coordinate_space", "auto")),
            image_width=float(args["image_width"]) if args.get("image_width") else None,
            image_height=float(args["image_height"]) if args.get("image_height") else None,
            offset_x=self.click_offset_x,
            offset_y=self.click_offset_y,
        )

    def reset_abort(self) -> None:
        self.abort_event.clear()

    def abort_all(self) -> None:
        """Immediately abort active pointer/UI loops and clear overlay."""
        self.abort_event.set()
        self.is_ui_busy = False
        self.stop_auto_scroll()
        if self.overlay is not None:
            self.overlay.clear_all()

    def stop_auto_scroll(self) -> None:
        """Stop any active reels auto-scroll loop."""
        with self._reels_lock:
            if self._reels_stop is not None:
                self._reels_stop.set()
            self._reels_stop = None
            self._reels_thread = None

    def run(self, name: str, arguments: dict[str, Any]) -> str:
        """Dispatch a tool call and return a JSON string result."""
        ui_mutating = {
            "press_key",
            "type_text",
            "scroll_screen",
            "move_cursor",
            "click_at",
            "drag_mouse",
            "click_ui_element",
            "type_in_ui_element",
            "click_number",
        }
        t0 = time.monotonic()
        lane = classify_tool_lane(name)
        try:
            mode = getattr(self, "execution_mode", "full_auto")
            if mode == "read_only" and name in READ_ONLY_BLOCKED_TOOLS:
                msg = f"Blocked '{name}': execution_mode is 'read_only'. Switch to Full Auto or Ask First to perform actions."
                self.ledger.record_tool_call(name, lane, (time.monotonic() - t0) * 1000.0, ok=False, error=msg)
                return json.dumps({"error": msg, "read_only": True})

            if name in ui_mutating:
                self.is_ui_busy = True
            handler = {
                "get_latest_emails": self._get_latest_emails,
                "read_email": self._read_email,
                "draft_email": self._draft_email,
                "get_system_status": self._get_system_status,
                "open_application": self._open_application,
                "quit_application": self._quit_application,
                "open_url": self._open_url,
                "set_volume": self._set_volume,
                "get_clipboard": self._get_clipboard,
                "set_clipboard": self._set_clipboard,
                "toggle_dark_mode": self._toggle_dark_mode,
                "sleep_display": self._sleep_display,
                "trash_path": self._trash_path,
                "run_shell_command": self._run_shell_command,
                "press_key": self._press_key,
                "type_text": self._type_text,
                "scroll_screen": self._scroll_screen,
                "auto_scroll_reels": self._auto_scroll_reels,
                "see_screen": self._see_screen,
                "point_at": self._point_at,
                "highlight_box": self._highlight_box,
                "clear_overlay": self._clear_overlay,
                "move_cursor": self._move_cursor,
                "click_at": self._click_at,
                "drag_mouse": self._drag_mouse,
                "draw_circle": self._draw_circle,
                "draw_arrow": self._draw_arrow,
                "draw_note": self._draw_note,
                "draw_sketch": self._draw_sketch,
                "listen_to_mac_audio": self._listen_to_mac_audio,
                "save_memory": self._save_memory,
                "log_life_event": self._log_life_event,
                "search_memory": self._search_memory,
                "list_memories": self._list_memories,
                "forget_memory": self._forget_memory,
                "run_background_task": self._run_background_task,
                "schedule_reminder": self._schedule_reminder,
                "list_background_tasks": self._list_background_tasks,
                "cancel_background_task": self._cancel_background_task,
                "list_shortcuts": self._list_shortcuts,
                "run_shortcut": self._run_shortcut,
                "control_media": self._control_media,
                "list_ui_elements": self._list_ui_elements,
                "click_ui_element": self._click_ui_element,
                "type_in_ui_element": self._type_in_ui_element,
                "calibrate_pointer": self._calibrate_pointer,
                "arrange_window": self._arrange_window,
                "browser_navigate": self._browser_navigate,
                "browser_tabs": self._browser_tabs,
                "browser_snapshot": self._browser_snapshot,
                "browser_click": self._browser_click,
                "browser_type": self._browser_type,
                "browser_select_option": self._browser_select_option,
                "browser_press_key": self._browser_press_key,
                "browser_scroll": self._browser_scroll,
                "browser_eval": self._browser_eval,
                "browser_screenshot": self._browser_screenshot,
                "browser_connect_cdp": self._browser_connect_cdp,
                "list_mcp_servers": self._list_mcp_servers,
                "list_mcp_tools": self._list_mcp_tools,
                "call_mcp_tool": self._call_mcp_tool,
                "scrape_webpage": self._scrape_webpage,
                "uk_legal_search": self._uk_legal_search,
                "uk_legislation_read": self._uk_legislation_read,
                "uk_caselaw_read": self._uk_caselaw_read,
                "bailii_lookup": self._bailii_lookup,
                "apple_calendar_list": self._apple_calendar_list,
                "apple_calendar_create": self._apple_calendar_create,
                "apple_calendar_delete": self._apple_calendar_delete,
                "apple_reminders_list": self._apple_reminders_list,
                "apple_reminders_create": self._apple_reminders_create,
                "apple_reminders_complete": self._apple_reminders_complete,
                "show_numbers": self._show_numbers,
                "click_number": self._click_number,
                "hide_numbers": self._hide_numbers,
                "save_workflow": self._save_workflow,
                "run_workflow": self._run_workflow,
                "list_workflows": self._list_workflows,
                "delete_workflow": self._delete_workflow,
            }.get(name)

            if handler is None:
                self.ledger.record_tool_call(
                    name, lane, (time.monotonic() - t0) * 1000.0, ok=False, error="Unknown tool"
                )
                return json.dumps({"error": f"Unknown tool: {name}"})

            validation_err = validate_tool_arguments(name, arguments)
            if validation_err is not None:
                self.ledger.record_tool_call(
                    name, lane, (time.monotonic() - t0) * 1000.0, ok=False, error=validation_err
                )
                return json.dumps({"error": validation_err})

            if mode == "ask_first" and name in ASK_FIRST_TOOLS:
                cb = getattr(self, "confirm_callback", None)
                if cb is None:
                    msg = f"Confirmation required for '{name}' in ask_first mode."
                    self.ledger.record_tool_call(name, lane, (time.monotonic() - t0) * 1000.0, ok=False, error=msg)
                    return json.dumps({"needs_confirmation": True, "tool": name, "arguments": arguments, "error": msg})
                if not cb(name, arguments):
                    msg = f"Action '{name}' was declined by the user."
                    self.ledger.record_tool_call(name, lane, (time.monotonic() - t0) * 1000.0, ok=False, error=msg)
                    return json.dumps({"error": msg, "declined": True})

            result = handler(arguments)
            is_aborted = isinstance(result, dict) and bool(result.get("aborted"))
            err_str = str(result.get("error", "")) if isinstance(result, dict) else ""
            self.ledger.record_tool_call(
                name,
                lane,
                (time.monotonic() - t0) * 1000.0,
                ok=(not err_str and not is_aborted),
                aborted=is_aborted,
                error=err_str,
            )
            return json.dumps(result, ensure_ascii=False)
        except GmailNotConfiguredError as exc:
            self.ledger.record_tool_call(
                name, lane, (time.monotonic() - t0) * 1000.0, ok=False, error=str(exc)
            )
            return json.dumps({"error": str(exc), "needs_gmail_setup": True})
        except Exception as exc:
            err_msg = str(exc).strip() or f"{exc.__class__.__name__}: operation failed"
            self.ledger.record_tool_call(
                name, lane, (time.monotonic() - t0) * 1000.0, ok=False, error=err_msg
            )
            return json.dumps({"error": err_msg})
        finally:
            self.is_ui_busy = False

    def _get_latest_emails(self, args: dict[str, Any]) -> Any:
        return self.gmail.list_latest_emails(
            max_results=int(args.get("max_results", 5)),
            unread_only=bool(args.get("unread_only", False)),
            query=str(args.get("query", "")),
        )

    def _read_email(self, args: dict[str, Any]) -> Any:
        msg_id = str(args.get("message_id", "")).strip()
        if not msg_id:
            return {"error": "message_id is required"}
        return self.gmail.read_email(msg_id)

    def _draft_email(self, args: dict[str, Any]) -> Any:
        to = str(args.get("to", "")).strip()
        subject = str(args.get("subject", "")).strip()
        body = str(args.get("body", "")).strip()
        if not to or not subject:
            return {"error": "'to' and 'subject' are required"}
        return self.gmail.create_draft(to=to, subject=subject, body=body)

    def _get_system_status(self, _args: dict[str, Any]) -> dict[str, Any]:
        now = datetime.datetime.now().strftime("%A, %B %d, %Y at %I:%M %p")
        battery = "unknown"
        try:
            out = subprocess.check_output(
                ["/usr/bin/pmset", "-g", "batt"], text=True, timeout=3
            )
            match = re.search(r"(\d+%);\s*([^;]+);", out)
            if match:
                battery = f"{match.group(1)} ({match.group(2).strip()})"
        except Exception:
            pass

        disk = shutil.disk_usage("C:\\" if sys.platform == "win32" else "/")
        disk_free_gb = round(disk.free / (1024**3), 1)
        disk_total_gb = round(disk.total / (1024**3), 1)
        load_1m = round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else 0.0
        return {
            "local_time": now,
            "battery": battery,
            "cpu_load_1m": load_1m,
            "disk_free_gb": disk_free_gb,
            "disk_total_gb": disk_total_gb,
            "platform": sys.platform,
        }

    def _open_application(self, args: dict[str, Any]) -> dict[str, str]:
        app_name = str(args.get("app_name", "")).strip()
        if not app_name or not re.fullmatch(r"[\w .+-]{1,64}", app_name):
            return {"error": "Invalid application name"}
        if sys.platform == "win32":
            from jarvis.win_platform import win_open_application

            return win_open_application(app_name)
        proc = subprocess.run(
            ["/usr/bin/open", "-a", app_name],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            return {"error": proc.stderr.strip() or f"Could not open {app_name}"}
        return {"status": "opened", "app_name": app_name}

    def _quit_application(self, args: dict[str, Any]) -> dict[str, str]:
        app_name = str(args.get("app_name", "")).strip()
        if not app_name or not re.fullmatch(r"[\w .+-]{1,64}", app_name):
            return {"error": "Invalid application name"}
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", f'tell application "{app_name}" to quit'],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            return {"error": proc.stderr.strip() or f"Could not quit {app_name}"}
        return {"status": "quit_requested", "app_name": app_name}

    def _open_url(self, args: dict[str, Any]) -> dict[str, str]:
        url = str(args.get("url", "")).strip()
        if not url.startswith(("https://", "http://")):
            return {"error": "URL must start with https:// or http://"}
        if sys.platform == "win32":
            webbrowser.open(url)
        else:
            subprocess.run(["/usr/bin/open", url], check=True, timeout=5)
        return {"status": "opened", "url": url}

    def _set_volume(self, args: dict[str, Any]) -> dict[str, Any]:
        if sys.platform == "win32":
            from jarvis.win_platform import win_set_volume

            return win_set_volume(
                level=(int(args["level"]) if "level" in args else None),
                delta=(int(args["delta"]) if "delta" in args and "level" not in args else None),
            )
        if "delta" in args and "level" not in args:
            current = 50
            try:
                out = subprocess.check_output(
                    ["/usr/bin/osascript", "-e", "output volume of (get volume settings)"],
                    text=True,
                    timeout=3,
                ).strip()
                current = int(out)
            except Exception:
                pass
            level = max(0, min(100, current + int(args["delta"])))
        else:
            level = max(0, min(100, int(args.get("level", 50))))
        subprocess.run(
            ["/usr/bin/osascript", "-e", f"set volume output volume {level}"],
            check=True,
            timeout=3,
        )
        actual_level = level
        try:
            readback = subprocess.check_output(
                ["/usr/bin/osascript", "-e", "output volume of (get volume settings)"],
                text=True,
                timeout=3,
            ).strip()
            actual_level = int(readback)
        except Exception:
            pass
        return {
            "status": "ok",
            "requested_volume": level,
            "volume": actual_level,
            "verified": abs(actual_level - level) <= 2,
        }

    def _get_clipboard(self, _args: dict[str, Any]) -> dict[str, str]:
        text = subprocess.check_output(["/usr/bin/pbpaste"], text=True, timeout=3)
        return {"clipboard": text[:2000]}

    def _set_clipboard(self, args: dict[str, Any]) -> dict[str, Any]:
        text = str(args.get("text", ""))
        subprocess.run(["/usr/bin/pbcopy"], input=text, text=True, check=True, timeout=3)
        return {"status": "copied", "length": len(text)}

    def _toggle_dark_mode(self, args: dict[str, Any]) -> dict[str, Any]:
        enabled = args.get("enabled")
        if enabled is None:
            script = 'tell application "System Events" to tell appearance preferences to set dark mode to not dark mode'
        else:
            val = "true" if bool(enabled) else "false"
            script = f'tell application "System Events" to tell appearance preferences to set dark mode to {val}'
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            return {"error": proc.stderr.strip() or "Failed to toggle dark mode"}
        result: dict[str, Any] = {"status": "ok"}
        try:
            rb = subprocess.check_output(
                [
                    "/usr/bin/osascript",
                    "-e",
                    'tell application "System Events" to tell appearance preferences to get dark mode',
                ],
                text=True,
                timeout=3,
            ).strip().lower()
            actual = rb == "true"
            result["dark_mode"] = actual
            result["verified"] = True if enabled is None else (actual == bool(enabled))
        except Exception:
            pass
        return result

    def _sleep_display(self, _args: dict[str, Any]) -> dict[str, str]:
        subprocess.run(["/usr/bin/pmset", "displaysleepnow"], check=True, timeout=5)
        return {"status": "display_asleep"}

    def _trash_path(self, args: dict[str, Any]) -> dict[str, str]:
        if not self.allow_mac_control:
            return {"error": "Mac file control is disabled in ~/.jarvis/config.json"}
        raw = str(args.get("path", "")).strip()
        if not raw:
            return {"error": "path is required"}
        target = Path(raw).expanduser().resolve()
        if target in PROTECTED_TRASH_PATHS:
            return {"error": f"Refusing to trash protected path: {target}"}
        if not target.exists():
            return {"error": f"Path does not exist: {target}"}

        proc = subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                f'tell application "Finder" to delete POSIX file "{target}"',
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return {"error": proc.stderr.strip() or f"Failed to move {target} to Trash"}
        return {"status": "moved_to_trash", "path": str(target)}

    def _run_shell_command(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.allow_mac_control:
            return {"error": "Mac shell control is disabled in ~/.jarvis/config.json"}
        command = str(args.get("command", "")).strip()
        blocked = is_command_blocked(command)
        if blocked:
            return {"error": blocked}

        proc = subprocess.run(
            ["/bin/zsh", "-lc", command],
            cwd=str(Path.home()),
            capture_output=True,
            text=True,
            timeout=15,
        )
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip()[:3000],
            "stderr": proc.stderr.strip()[:1000],
        }

    def _require_accessibility(self) -> dict[str, Any] | None:
        if not self.allow_mac_control:
            return {"error": "Desktop UI control is disabled in ~/.jarvis/config.json"}
        if sys.platform == "win32":
            return None
        if not is_accessibility_trusted(prompt=False):
            return {
                "error": (
                    "Accessibility permission is still not active for JARVIS. "
                    "In System Settings -> Privacy & Security -> Accessibility, remove any old JARVIS entry "
                    "with the minus button, add ~/Applications/JARVIS.app with +, and restart JARVIS."
                ),
                "needs_accessibility": True,
            }
        return None

    def _press_key(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        key = str(args.get("key", "")).strip()
        mods = args.get("modifiers")
        mod_list = [str(m) for m in mods] if isinstance(mods, list) else None
        if sys.platform == "win32":
            from jarvis.win_platform import win_press_key

            return win_press_key(key, modifiers=mod_list)
        return press_key(key, modifiers=mod_list, abort_event=self.abort_event)

    def _type_text(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        if sys.platform == "win32":
            from jarvis.win_platform import win_type_text

            return win_type_text(
                str(args.get("text", "")),
                press_return=bool(args.get("press_return", False)),
            )
        return type_text(
            str(args.get("text", "")),
            press_return=bool(args.get("press_return", False)),
            abort_event=self.abort_event,
        )

    def _snapshot_stream_frame(self) -> tuple[int, bytes] | None:
        """Return (frame_seq, raw_jpeg_bytes) when the live screen stream is running."""
        try:
            from jarvis.live_screen import get_shared_screen_stream

            stream = get_shared_screen_stream()
            if not stream.is_running:
                return None
            frame = stream.get_latest_frame(max_age_seconds=1.0)
            if frame is None:
                return None
            return frame.seq, frame.raw_jpeg_bytes
        except Exception:
            return None

    def _check_screen_changed(
        self,
        before: tuple[int, bytes] | None,
        wait_seconds: float,
    ) -> bool | None:
        """Return True/False if a newer live frame arrived and changed, else None."""
        if before is None:
            return None
        try:
            from jarvis.live_screen import get_shared_screen_stream

            time.sleep(wait_seconds)
            stream = get_shared_screen_stream()
            after = stream.wait_for_frame(after_seq=before[0], timeout=0.25)
            if after is None or after.seq <= before[0]:
                return None
            return after.raw_jpeg_bytes != before[1]
        except Exception:
            return None

    def _scroll_screen(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        direction = str(args.get("direction", "down"))
        amount = int(args.get("amount", 8))
        before = self._snapshot_stream_frame()
        if sys.platform == "win32":
            from jarvis.win_platform import win_scroll_screen

            res = win_scroll_screen(direction=direction, amount=amount)
        else:
            res = scroll_screen(direction=direction, amount=amount, abort_event=self.abort_event)
        if isinstance(res, dict) and not res.get("error") and not res.get("aborted"):
            try:
                from jarvis.reflexes import record_scroll_context

                record_scroll_context(direction.strip().lower())
            except Exception:
                pass
            changed = self._check_screen_changed(before, wait_seconds=0.12)
            if changed is not None:
                res["screen_changed"] = changed
        return res

    def _auto_scroll_reels(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action", "start")).strip().lower()
        if action == "stop":
            self.stop_auto_scroll()
            return {"status": "stopped"}

        err = self._require_accessibility()
        if err is not None:
            return err

        interval = max(3.0, min(120.0, float(args.get("interval_seconds", 15.0))))
        mode = str(args.get("mode", "down_arrow")).strip().lower()
        self.stop_auto_scroll()

        stop_ev = threading.Event()

        def loop() -> None:
            while not stop_ev.wait(interval):
                if mode == "scroll":
                    scroll_screen("down", 10)
                else:
                    press_key("down")

        thread = threading.Thread(target=loop, daemon=True)
        with self._reels_lock:
            self._reels_stop = stop_ev
            self._reels_thread = thread
        thread.start()
        return {
            "status": "started",
            "interval_seconds": interval,
            "mode": mode,
        }

    def _see_screen(self, args: dict[str, Any]) -> dict[str, Any]:
        if sys.platform == "win32":
            from jarvis.win_platform import win_capture_screen

            return win_capture_screen(self.screen_path)
        if self.overlay is not None:
            self.overlay.set_hud("◈ J.A.R.V.I.S. • Looking at screen…")
        shot = capture_screen(self.screen_path)
        display = get_display_info()
        result: dict[str, Any] = {
            "screen_width": display["logical_width"],
            "screen_height": display["logical_height"],
            "pixel_width": display["pixel_width"],
            "pixel_height": display["pixel_height"],
            "backing_scale": display["backing_scale"],
        }
        if "error" in shot:
            result["screen_error"] = shot["error"]
            if shot.get("needs_screen_recording"):
                result["needs_screen_recording"] = True
        else:
            result["screenshot_path"] = shot["path"]
            result["screen_width"] = shot["width"]
            result["screen_height"] = shot["height"]
            for extra_k in (
                "stream_active",
                "stream_backend",
                "frame_seq",
                "frame_age_ms",
                "cursor_x",
                "cursor_y",
            ):
                if extra_k in shot and shot[extra_k] is not None:
                    result[extra_k] = shot[extra_k]

        if bool(args.get("include_ui_tree", True)):
            ui = get_frontmost_ui_elements(max_elements=80)
            result["ui_tree"] = ui
        return result

    def _point_at(self, args: dict[str, Any]) -> dict[str, Any]:
        cal = self._calibrate_xy(args.get("x", 0), args.get("y", 0), args)
        x, y = cal["x"], cal["y"]
        label = str(args.get("label", ""))
        duration = float(args.get("duration", 6.0))
        if self.overlay is not None:
            self.overlay.show_pointer(
                x, y, label=label, auto_clear_seconds=max(1.0, min(30.0, duration))
            )
            return {
                "status": "pointing",
                "x": round(x),
                "y": round(y),
                "label": label,
                "coordinate_space": cal["coordinate_space"],
                "backing_scale": cal["backing_scale"],
            }
        return {"error": "Overlay is only active in the JARVIS menu bar app."}

    def _highlight_box(self, args: dict[str, Any]) -> dict[str, Any]:
        cal = self._calibrate_xy(args.get("x", 0), args.get("y", 0), args)
        x, y = cal["x"], cal["y"]
        w = float(args.get("width", 0)) / (cal["scale_x"] or 1.0)
        h = float(args.get("height", 0)) / (cal["scale_y"] or 1.0)
        label = str(args.get("label", ""))
        duration = float(args.get("duration", 6.0))
        if self.overlay is not None:
            self.overlay.show_box(
                x, y, w, h, label=label, auto_clear_seconds=max(1.0, min(30.0, duration))
            )
            return {
                "status": "highlighted",
                "x": round(x),
                "y": round(y),
                "width": round(w),
                "height": round(h),
                "coordinate_space": cal["coordinate_space"],
            }
        return {"error": "Overlay is only active in the JARVIS menu bar app."}

    def _clear_overlay(self, _args: dict[str, Any]) -> dict[str, str]:
        if self.overlay is not None:
            self.overlay.clear_annotations()
        return {"status": "cleared"}

    def _move_cursor(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        x = float(args.get("x", 0))
        y = float(args.get("y", 0))
        label = str(args.get("label", ""))
        if self.overlay is not None:
            self.overlay.set_hud("◈ J.A.R.V.I.S. • Moving pointer (Esc×2 or move mouse to pause)")
        return move_cursor_smooth(
            x,
            y,
            overlay=self.overlay,
            speed=self.cursor_speed,
            label=label,
            abort_event=self.abort_event,
            coordinate_space=str(args.get("coordinate_space", "auto")),
            image_width=float(args["image_width"]) if args.get("image_width") else None,
            image_height=float(args["image_height"]) if args.get("image_height") else None,
            offset_x=self.click_offset_x,
            offset_y=self.click_offset_y,
        )

    def _click_at(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        x = float(args.get("x", 0))
        y = float(args.get("y", 0))
        button = str(args.get("button", "left"))
        clicks = int(args.get("clicks", 1))
        label = str(args.get("label", ""))
        if self.overlay is not None:
            hud_target = f" '{label}'" if label else ""
            self.overlay.set_hud(
                f"◈ J.A.R.V.I.S. • Clicking{hud_target} (Esc×2 or move mouse to pause)"
            )
        before = self._snapshot_stream_frame()
        res = click_at(
            x,
            y,
            button=button,
            clicks=clicks,
            overlay=self.overlay,
            speed=self.cursor_speed,
            label=label,
            abort_event=self.abort_event,
            coordinate_space=str(args.get("coordinate_space", "auto")),
            image_width=float(args["image_width"]) if args.get("image_width") else None,
            image_height=float(args["image_height"]) if args.get("image_height") else None,
            offset_x=self.click_offset_x,
            offset_y=self.click_offset_y,
        )
        if isinstance(res, dict) and not res.get("error") and not res.get("aborted"):
            changed = self._check_screen_changed(before, wait_seconds=0.22)
            if changed is not None:
                res["screen_changed"] = changed
        return res

    def _drag_mouse(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        return drag_mouse(
            from_x=float(args.get("from_x", 0)),
            from_y=float(args.get("from_y", 0)),
            to_x=float(args.get("to_x", 0)),
            to_y=float(args.get("to_y", 0)),
            overlay=self.overlay,
            speed=self.cursor_speed,
            abort_event=self.abort_event,
            coordinate_space=str(args.get("coordinate_space", "auto")),
            image_width=float(args["image_width"]) if args.get("image_width") else None,
            image_height=float(args["image_height"]) if args.get("image_height") else None,
            offset_x=self.click_offset_x,
            offset_y=self.click_offset_y,
        )

    def _calibrate_pointer(self, args: dict[str, Any]) -> dict[str, Any]:
        return calibrate_pointer(
            probe=bool(args.get("probe", False)),
            offset_x=self.click_offset_x,
            offset_y=self.click_offset_y,
        )

    def _draw_circle(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.overlay is None:
            return {"error": "Overlay is only active in the JARVIS menu bar app."}
        cal = self._calibrate_xy(args.get("x", 0), args.get("y", 0), args)
        x, y = cal["x"], cal["y"]
        radius = float(args.get("radius", 36))
        label = str(args.get("label", ""))
        duration = float(args.get("duration", 6.0))
        self.overlay.show_circle(
            x, y, radius=radius, label=label, auto_clear_seconds=max(1.0, min(30.0, duration))
        )
        return {"status": "circle_drawn", "x": round(x), "y": round(y), "radius": radius}

    def _draw_arrow(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.overlay is None:
            return {"error": "Overlay is only active in the JARVIS menu bar app."}
        c1 = self._calibrate_xy(args.get("x1", 0), args.get("y1", 0), args)
        c2 = self._calibrate_xy(args.get("x2", 0), args.get("y2", 0), args)
        x1, y1 = c1["x"], c1["y"]
        x2, y2 = c2["x"], c2["y"]
        label = str(args.get("label", ""))
        duration = float(args.get("duration", 6.0))
        self.overlay.show_arrow(
            x1, y1, x2, y2, label=label, auto_clear_seconds=max(1.0, min(30.0, duration))
        )
        return {"status": "arrow_drawn", "from": [round(x1), round(y1)], "to": [round(x2), round(y2)]}

    def _draw_note(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.overlay is None:
            return {"error": "Overlay is only active in the JARVIS menu bar app."}
        cal = self._calibrate_xy(args.get("x", 0), args.get("y", 0), args)
        x, y = cal["x"], cal["y"]
        text = str(args.get("text", "")).strip()
        duration = float(args.get("duration", 8.0))
        self.overlay.show_note(x, y, text, auto_clear_seconds=max(1.0, min(30.0, duration)))
        return {"status": "note_drawn", "x": round(x), "y": round(y), "text": text}

    def _draw_sketch(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.overlay is None:
            return {"error": "Overlay is only active in the JARVIS menu bar app."}
        raw_pts = args.get("points") or []
        pts = [(float(p[0]), float(p[1])) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
        if len(pts) < 2:
            return {"error": "Provide at least 2 [x, y] points."}
        label = str(args.get("label", ""))
        duration = float(args.get("duration", 8.0))
        self.overlay.show_sketch(pts, label=label, auto_clear_seconds=max(1.0, min(30.0, duration)))
        return {"status": "sketch_drawn", "point_count": len(pts)}

    def _listen_to_mac_audio(self, args: dict[str, Any]) -> dict[str, Any]:
        seconds = float(args.get("seconds", 6.0))
        if self.system_audio.is_running:
            audio = self.system_audio.snapshot_recent(seconds)
            if audio.size > 0 and float(np.sqrt(np.mean(np.square(audio)))) >= 0.0005:
                if self.voice is None:
                    return {"status": "captured", "samples": int(audio.size)}
                transcript = self.voice.transcribe(audio)
                return {
                    "status": "transcribed_from_live_buffer",
                    "seconds": seconds,
                    "transcript": transcript or "(music or non-speech audio detected)",
                }
        if self.overlay is not None:
            self.overlay.set_hud(f"◈ J.A.R.V.I.S. • Listening to Mac audio ({int(seconds)}s)…")
        audio, status = self.system_audio.capture_clip(seconds=seconds)
        if audio is None:
            return {"status": "no_audio", "detail": status}
        if self.voice is None:
            return {"status": "captured", "samples": int(audio.size)}
        transcript = self.voice.transcribe(audio)
        return {
            "status": "transcribed",
            "seconds": seconds,
            "transcript": transcript or "(music or non-speech audio detected)",
        }

    def _save_memory(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.memory.save_memory(str(args.get("key", "")), str(args.get("value", "")))

    def _log_life_event(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.memory.log_life_event(
            summary=str(args.get("summary", "")),
            category=str(args.get("category", "life")),
        )

    def _search_memory(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.memory.search_memory(str(args.get("query", "")))

    def _list_memories(self, _args: dict[str, Any]) -> dict[str, Any]:
        store = self.memory.list_all()
        return {
            "custom_instructions": self.memory.load_instructions(),
            **store,
        }

    def _forget_memory(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.memory.forget_memory(str(args.get("key", "")))

    def _run_background_task(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.allow_mac_control:
            return {"error": "Mac background control is disabled in ~/.jarvis/config.json"}
        command = str(args.get("command", "")).strip()
        blocked = is_command_blocked(command)
        if blocked:
            return {"error": blocked}
        name = str(args.get("name", "")).strip() or command[:40]
        return self.background.run_task(name, command)

    def _schedule_reminder(self, args: dict[str, Any]) -> dict[str, Any]:
        msg = str(args.get("message", "")).strip()
        delay = float(args.get("delay_seconds", 60))
        if not msg:
            return {"error": "message is required"}
        return self.background.schedule_reminder(msg, delay)

    def _list_background_tasks(self, _args: dict[str, Any]) -> dict[str, Any]:
        return {"tasks": self.background.list_tasks()}

    def _cancel_background_task(self, args: dict[str, Any]) -> dict[str, str]:
        return self.background.cancel_task(str(args.get("task_id", "")).strip())

    def _list_shortcuts(self, _args: dict[str, Any]) -> dict[str, Any]:
        proc = subprocess.run(
            ["/usr/bin/shortcuts", "list"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return {"error": proc.stderr.strip() or "Could not list macOS Shortcuts."}
        names = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        return {"shortcuts": names}

    def _run_shortcut(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.allow_mac_control:
            return {"error": "Mac Shortcuts control is disabled in ~/.jarvis/config.json"}
        requested = str(args.get("name", "")).strip()
        if not requested:
            return {"error": "Shortcut name is required."}

        listed = self._list_shortcuts({})
        shortcuts = listed.get("shortcuts", [])
        chosen = requested
        if shortcuts:
            lower_map = {s.lower(): s for s in shortcuts}
            if requested.lower() in lower_map:
                chosen = lower_map[requested.lower()]
            else:
                matches = [s for s in shortcuts if requested.lower() in s.lower()]
                if matches:
                    chosen = matches[0]

        cmd = ["/usr/bin/shortcuts", "run", chosen]
        input_text = str(args.get("input_text", ""))
        tmp_in: Path | None = None
        try:
            if input_text:
                with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
                    f.write(input_text)
                    tmp_in = Path(f.name)
                cmd.extend(["-i", str(tmp_in)])
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return {
                "status": "ok" if proc.returncode == 0 else "error",
                "shortcut": chosen,
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:1500],
                "stderr": proc.stderr.strip()[:500],
            }
        finally:
            if tmp_in is not None:
                tmp_in.unlink(missing_ok=True)

    def _control_media(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action", "now_playing")).strip().lower()
        if sys.platform == "win32":
            from jarvis.win_platform import win_media_control

            return win_media_control(action)
        query = str(args.get("query", "")).strip()
        app_pref = str(args.get("app", "auto")).strip().lower()

        target_app = "Music"
        if app_pref == "spotify":
            target_app = "Spotify"
        elif app_pref == "auto":
            sp_check = subprocess.run(
                ["/usr/bin/pgrep", "-x", "Spotify"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if sp_check.returncode == 0:
                target_app = "Spotify"

        if target_app == "Spotify":
            return self._control_spotify(action)
        return self._control_apple_music(action, query)

    def _control_spotify(self, action: str) -> dict[str, Any]:
        prev_state = ""
        if action in ("play", "pause", "play_pause"):
            try:
                pre = subprocess.run(
                    ["/usr/bin/osascript", "-e", 'tell application "Spotify" to return (player state as string)'],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                prev_state = pre.stdout.strip().lower()
            except Exception:
                pass
        cmd_map = {
            "play": 'tell application "Spotify" to play',
            "pause": 'tell application "Spotify" to pause',
            "play_pause": 'tell application "Spotify" to playpause',
            "next": 'tell application "Spotify" to next track',
            "previous": 'tell application "Spotify" to previous track',
        }
        if action in cmd_map:
            subprocess.run(["/usr/bin/osascript", "-e", cmd_map[action]], check=True, timeout=5)
        info = subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                'tell application "Spotify" to return (player state as string) & " | " & (name of current track) & " | " & (artist of current track)',
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        parts = [p.strip() for p in info.stdout.strip().split("|")]
        cur_state = parts[0] if len(parts) > 0 else "unknown"
        out: dict[str, Any] = {
            "app": "Spotify",
            "player_state": cur_state,
            "track": parts[1] if len(parts) > 1 else "",
            "artist": parts[2] if len(parts) > 2 else "",
        }
        if prev_state:
            out["previous_state"] = prev_state
            out["state_changed"] = cur_state.lower() != prev_state
        return out

    def _control_apple_music(self, action: str, query: str) -> dict[str, Any]:
        if action == "list_playlists":
            proc = subprocess.run(
                ["/usr/bin/osascript", "-e", 'tell application "Music" to get name of user playlists'],
                capture_output=True,
                text=True,
                timeout=6,
            )
            if proc.returncode != 0:
                return {"error": proc.stderr.strip() or "Could not query Music playlists."}
            raw = [p for p in proc.stdout.strip().split(", ") if p.strip()]
            return {"app": "Music", "playlists": [p.strip() for p in raw]}

        if action == "play_playlist":
            if not query:
                return {"error": "query playlist name is required for play_playlist"}
            proc = subprocess.run(
                ["/usr/bin/osascript", "-e", 'tell application "Music" to get name of user playlists'],
                capture_output=True,
                text=True,
                timeout=6,
            )
            if proc.returncode != 0:
                return {"error": proc.stderr.strip() or "Could not query Music playlists."}
            raw_names = [p for p in proc.stdout.rstrip("\n").split(", ") if p.strip()]
            q_low = query.lower().strip()
            matched = next((p for p in raw_names if p.strip().lower() == q_low), None)
            if matched is None:
                matched = next((p for p in raw_names if q_low in p.strip().lower()), None)
            if matched is None:
                return {
                    "error": f"No playlist matching '{query}' found in Apple Music.",
                    "available_playlists": [p.strip() for p in raw_names],
                }
            safe_pl = matched.replace('"', '\\"')
            play_proc = subprocess.run(
                ["/usr/bin/osascript", "-e", f'tell application "Music" to play playlist "{safe_pl}"'],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if play_proc.returncode != 0:
                return {"error": play_proc.stderr.strip() or f"Failed to play playlist {matched}"}
            state = self._music_now_playing()
            state["playlist"] = matched.strip()
            return state

        if action == "play_track":
            if not query:
                return {"error": "query track/artist name is required for play_track"}
            safe_q = query.replace('"', '\\"')
            script = (
                'tell application "Music"\n'
                f'  set hits to (every track of playlist "Library" whose name contains "{safe_q}" or artist contains "{safe_q}")\n'
                '  if (count of hits) > 0 then\n'
                '    play item 1 of hits\n'
                '    return "playing"\n'
                '  else\n'
                '    return "not_found"\n'
                '  end if\n'
                'end tell'
            )
            proc = subprocess.run(
                ["/usr/bin/osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if "not_found" in proc.stdout:
                return {"error": f"No track or artist matching '{query}' found in Music library."}
            if proc.returncode != 0:
                return {"error": proc.stderr.strip() or "Track search failed."}
            return self._music_now_playing()

        prev_state = ""
        if action in ("play", "pause", "play_pause"):
            prev_state = str(self._music_now_playing().get("player_state", "")).lower()
        cmd_map = {
            "play": 'tell application "Music" to play',
            "pause": 'tell application "Music" to pause',
            "play_pause": 'tell application "Music" to playpause',
            "next": 'tell application "Music" to next track',
            "previous": 'tell application "Music" to previous track',
        }
        if action in cmd_map:
            subprocess.run(["/usr/bin/osascript", "-e", cmd_map[action]], check=True, timeout=6)
        state = self._music_now_playing()
        if prev_state:
            state["previous_state"] = prev_state
            state["state_changed"] = str(state.get("player_state", "")).lower() != prev_state
        return state

    def _music_now_playing(self) -> dict[str, Any]:
        script = (
            'tell application "Music"\n'
            '  set st to (player state as string)\n'
            '  set tr to ""\n'
            '  set ar to ""\n'
            '  try\n'
            '    set tr to name of current track\n'
            '    set ar to artist of current track\n'
            '  end try\n'
            '  return st & " | " & tr & " | " & ar\n'
            'end tell'
        )
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        parts = [p.strip() for p in proc.stdout.strip().split("|")]
        return {
            "app": "Music",
            "player_state": parts[0] if len(parts) > 0 else "unknown",
            "track": parts[1] if len(parts) > 1 else "",
            "artist": parts[2] if len(parts) > 2 else "",
        }

    def _arrange_window(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        pos = str(args.get("position", "left_half"))
        app_name = str(args.get("app_name", ""))
        if sys.platform == "win32":
            from jarvis.win_platform import win_arrange_window

            return win_arrange_window(position=pos, app_name=app_name)
        return arrange_window(position=pos, app_name=app_name)

    def _list_ui_elements(self, args: dict[str, Any]) -> dict[str, Any]:
        return get_frontmost_ui_elements(
            max_elements=60,
            filter_text=str(args.get("filter_text", "")),
            role=str(args.get("role", "")),
            app_name=str(args.get("app_name", "")),
        )

    def _click_ui_element(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        query = str(args.get("query", "")).strip()
        if self.overlay is not None:
            self.overlay.set_hud(
                f"◈ J.A.R.V.I.S. • Clicking '{query}' (Esc×2 or move mouse to pause)"
            )
        return click_ui_element(
            query=query,
            role=str(args.get("role", "")),
            app_name=str(args.get("app_name", "")),
            double_click=bool(args.get("double_click", False)),
            overlay=self.overlay,
            speed=self.cursor_speed,
            abort_event=self.abort_event,
        )

    def _type_in_ui_element(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        query = str(args.get("query", "")).strip()
        if self.overlay is not None:
            self.overlay.set_hud(f"◈ J.A.R.V.I.S. • Typing in '{query}'")
        return type_in_ui_element(
            query=query,
            text=str(args.get("text", "")),
            app_name=str(args.get("app_name", "")),
            press_return=bool(args.get("press_return", False)),
            clear_first=bool(args.get("clear_first", True)),
            overlay=self.overlay,
            speed=self.cursor_speed,
            abort_event=self.abort_event,
        )

    def _browser_navigate(self, args: dict[str, Any]) -> dict[str, Any]:
        url = str(args.get("url", "")).strip()
        if self.overlay is not None:
            self.overlay.set_hud(f"◈ J.A.R.V.I.S. • Opening {url[:45]}")
        return self._get_browser().navigate(url=url, new_tab=bool(args.get("new_tab", False)))

    def _browser_tabs(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_idx = args.get("index")
        idx = int(raw_idx) if raw_idx is not None else None
        return self._get_browser().manage_tabs(
            action=str(args.get("action", "list")),
            index=idx,
            url=str(args.get("url", "")),
        )

    def _browser_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.overlay is not None:
            self.overlay.set_hud("◈ J.A.R.V.I.S. • Inspecting web DOM…")
        return self._get_browser().inspect_dom(
            filter_text=str(args.get("filter_text", "")),
            role=str(args.get("role", "")),
            max_elements=int(args.get("max_elements", 60)),
            include_text=bool(args.get("include_text", True)),
        )

    def _browser_click(self, args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", ""))
        if self.overlay is not None:
            label = target or str(args.get("ref", "")) or str(args.get("selector", ""))
            self.overlay.set_hud(f"◈ J.A.R.V.I.S. • Clicking DOM '{label[:28]}'")
        res = self._get_browser().click_element(
            target=target,
            selector=str(args.get("selector", "")),
            ref=str(args.get("ref", "")),
            role=str(args.get("role", "")),
            button=str(args.get("button", "left")),
            double_click=bool(args.get("double_click", False)),
        )
        if (
            self.overlay is not None
            and res.get("status") == "clicked"
            and res.get("screen_x") is not None
            and res.get("screen_y") is not None
        ):
            self.overlay.show_pointer(
                float(res["screen_x"]),
                float(res["screen_y"]),
                label=str(target or res.get("ref", ""))[:28],
                auto_clear_seconds=2.5,
            )
        return res

    def _browser_type(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._get_browser().type_element(
            text=str(args.get("text", "")),
            target=str(args.get("target", "")),
            selector=str(args.get("selector", "")),
            ref=str(args.get("ref", "")),
            role=str(args.get("role", "")),
            clear_first=bool(args.get("clear_first", True)),
            press_return=bool(args.get("press_return", False)),
        )

    def _browser_select_option(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._get_browser().select_option(
            value=str(args.get("value", "")),
            target=str(args.get("target", "")),
            selector=str(args.get("selector", "")),
            ref=str(args.get("ref", "")),
        )

    def _browser_press_key(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._get_browser().press_key(
            key=str(args.get("key", "")),
            target=str(args.get("target", "")),
            selector=str(args.get("selector", "")),
            ref=str(args.get("ref", "")),
        )

    def _browser_scroll(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._get_browser().scroll(
            direction=str(args.get("direction", "down")),
            amount=int(args.get("amount", 600)),
        )

    def _browser_eval(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._get_browser().eval_js(script=str(args.get("script", "")))

    def _browser_screenshot(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._get_browser().screenshot(
            path=str(args.get("path", "")),
            full_page=bool(args.get("full_page", False)),
        )

    def _browser_connect_cdp(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._get_browser().connect_cdp(
            cdp_url=str(args.get("cdp_url", self.cdp_url or DEFAULT_CDP_URL))
        )

    def _list_mcp_servers(self, _args: dict[str, Any]) -> dict[str, Any]:
        return self.mcp_bridge.list_servers()

    def _list_mcp_tools(self, args: dict[str, Any]) -> dict[str, Any]:
        server_name = str(args.get("server_name", "")).strip()
        if not server_name:
            return {"error": "server_name is required"}
        return self.mcp_bridge.list_tools(server_name)

    def _call_mcp_tool(self, args: dict[str, Any]) -> dict[str, Any]:
        server_name = str(args.get("server_name", "")).strip()
        tool_name = str(args.get("tool_name", "")).strip()
        if not server_name or not tool_name:
            return {"error": "server_name and tool_name are required"}
        raw_args = args.get("arguments") or {}
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args)
            except json.JSONDecodeError:
                raw_args = {}
        return self.mcp_bridge.call_tool(server_name, tool_name, raw_args)

    def _scrape_webpage(self, args: dict[str, Any]) -> dict[str, Any]:
        return scrape_webpage(
            url=str(args.get("url", "")),
            selector=str(args.get("selector", "")),
            extract_prices=bool(args.get("extract_prices", False)),
            stealth=bool(args.get("stealth", False)),
        )

    def _uk_legal_search(self, args: dict[str, Any]) -> dict[str, Any]:
        source = str(args.get("source", "caselaw")).strip().lower()
        query = str(args.get("query", ""))
        max_results = int(args.get("max_results", 8))
        if source in ("legislation", "statute", "statutes", "act", "si"):
            raw_year = args.get("year")
            return search_legislation(
                query=query,
                year=int(raw_year) if raw_year else None,
                max_results=max_results,
            )
        return search_caselaw(
            query=query,
            court=str(args.get("court", "")),
            max_results=max_results,
        )

    def _uk_legislation_read(self, args: dict[str, Any]) -> dict[str, Any]:
        return read_legislation(
            citation_or_path=str(args.get("target", "")),
            section=str(args.get("section", "")),
        )

    def _uk_caselaw_read(self, args: dict[str, Any]) -> dict[str, Any]:
        return read_caselaw(
            citation_or_url=str(args.get("target", "")),
            paragraph=str(args.get("paragraph", "")),
        )

    def _bailii_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        return bailii_lookup(citation_or_query=str(args.get("query", "")))

    def _apple_calendar_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return list_events(
            days=int(args.get("days", 7)),
            calendar_name=str(args.get("calendar_name", "")),
            start_iso=str(args.get("start_iso", "")),
            end_iso=str(args.get("end_iso", "")),
        )

    def _apple_calendar_create(self, args: dict[str, Any]) -> dict[str, Any]:
        return create_event(
            title=str(args.get("title", "")),
            start_iso=str(args.get("start_iso", "")),
            end_iso=str(args.get("end_iso", "")),
            calendar_name=str(args.get("calendar_name", "Calendar")),
            location=str(args.get("location", "")),
            notes=str(args.get("notes", "")),
            all_day=bool(args.get("all_day", False)),
        )

    def _apple_calendar_delete(self, args: dict[str, Any]) -> dict[str, Any]:
        return delete_event(
            title=str(args.get("title", "")),
            start_iso=str(args.get("start_iso", "")),
            calendar_name=str(args.get("calendar_name", "")),
        )

    def _apple_reminders_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return list_reminders(
            list_name=str(args.get("list_name", "")),
            include_completed=bool(args.get("include_completed", False)),
        )

    def _apple_reminders_create(self, args: dict[str, Any]) -> dict[str, Any]:
        return create_reminder(
            title=str(args.get("title", "")),
            list_name=str(args.get("list_name", "Reminders")),
            due_iso=str(args.get("due_iso", "")),
            notes=str(args.get("notes", "")),
            priority=int(args.get("priority", 0)),
        )

    def _apple_reminders_complete(self, args: dict[str, Any]) -> dict[str, Any]:
        return complete_reminder(
            title=str(args.get("title", "")),
            list_name=str(args.get("list_name", "")),
        )

    def _show_numbers(self, args: dict[str, Any]) -> dict[str, Any]:
        max_el = max(1, min(60, int(args.get("max_elements", 24))))
        app_name = str(args.get("app_name", ""))
        info = get_frontmost_ui_elements(max_elements=max_el, app_name=app_name)
        if "error" in info:
            return info
        elements = info.get("elements") or []
        self._number_map.clear()
        badges: list[dict[str, Any]] = []
        listed: list[dict[str, Any]] = []
        for idx, el in enumerate(elements[:max_el], start=1):
            cx = float(el.get("center_x", 0.0))
            cy = float(el.get("center_y", 0.0))
            entry = {
                "number": idx,
                "label": str(el.get("label", ""))[:60],
                "role": str(el.get("role", "")),
                "x": cx,
                "y": cy,
                "app": str(info.get("app", app_name)),
            }
            self._number_map[idx] = entry
            badges.append({"number": idx, "x": cx, "y": cy, "label": entry["label"]})
            listed.append({"number": idx, "label": entry["label"], "role": entry["role"], "x": round(cx), "y": round(cy)})
        if self.overlay is not None and badges:
            self.overlay.show_number_badges(badges, auto_clear_seconds=25.0)
        return {
            "status": "numbered",
            "app": info.get("app", app_name),
            "count": len(badges),
            "controls": listed,
        }

    def _click_number(self, args: dict[str, Any]) -> dict[str, Any]:
        err = self._require_accessibility()
        if err is not None:
            return err
        num = int(args.get("number", 0))
        entry = self._number_map.get(num)
        if entry is None:
            return {"error": f"No control labeled #{num}. Say or call show_numbers first."}
        res = self._click_at({
            "x": entry["x"],
            "y": entry["y"],
            "coordinate_space": "logical",
            "label": entry["label"] or f"#{num}",
        })
        if self.overlay is not None:
            self.overlay.clear_number_badges()
        if isinstance(res, dict):
            res.setdefault("number", num)
            res.setdefault("label", entry["label"])
        return res

    def _hide_numbers(self, _args: dict[str, Any]) -> dict[str, Any]:
        self._number_map.clear()
        if self.overlay is not None:
            self.overlay.clear_number_badges()
        return {"status": "cleared"}

    def _save_workflow(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.workflows.save_workflow(
            name=str(args.get("name", "")),
            steps=list(args.get("steps") or []),
        )

    def _run_workflow(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.workflows.run_workflow(str(args.get("name", "")), self)

    def _list_workflows(self, _args: dict[str, Any]) -> dict[str, Any]:
        items = self.workflows.list_workflows()
        return {"count": len(items), "workflows": items}

    def _delete_workflow(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.workflows.delete_workflow(str(args.get("name", "")))
