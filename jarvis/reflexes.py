"""Zero-LLM instant Reflex command matcher inspired by Jarhead's `ear.ts`."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jarvis.ledger import DailyLedger
    from jarvis.tools import ToolExecutor

_LEADING_WAKE_RE = re.compile(
    r"^(?:hey\s+|ok(?:ay)?\s+)?j\.?a\.?r\.?v\.?i\.?s\.?\s*[,:\-]*\s*",
    re.IGNORECASE,
)
_TRAILING_WAKE_RE = re.compile(
    r"[\s,]*(?:please|now|thanks|thank\s+you|jarvis)+$",
    re.IGNORECASE,
)
_MULTI_ACTION_RE = re.compile(
    r"\b(?:and\s+then|after\s+that|because|unless|instead|then\s+|while)\b|[?]",
    re.IGNORECASE,
)
_NON_APP_NOUNS = {
    "it",
    "this",
    "that",
    "email",
    "emails",
    "inbox",
    "link",
    "url",
    "website",
    "tab",
    "page",
    "file",
    "folder",
    "document",
    "settings",
    "latest",
    "last",
    "first",
    "something",
    "anything",
}
_NON_CLICK_TARGETS = {
    "it",
    "this",
    "that",
    "here",
    "there",
    "something",
    "anything",
    "the screen",
    "screen",
}

# Remembers the last scroll direction for 15s so "a little more" / "scroll back" work with 0 LLM wait.
_LAST_SCROLL_DIR: str | None = None
_LAST_SCROLL_TS: float = 0.0
_SCROLL_FOLLOWUP_WINDOW_S = 15.0

_MULTILINGUAL_SCROLL_DOWN = {
    "neeche scroll karo", "niche scroll karo", "scroll neeche",
    "desplázate hacia abajo", "desplazate hacia abajo", "baja",
    "fais défiler vers le bas", "descends",
    "nach unten scrollen", "scroll runter",
    "مرر للأسفل", "انزل",
    "向下滚动", "往下滚", "スクロールダウン", "下にスクロール",
}
_MULTILINGUAL_SCROLL_UP = {
    "upar scroll karo", "scroll upar",
    "desplázate hacia arriba", "desplazate hacia arriba", "sube",
    "fais défiler vers le haut", "remonte",
    "nach oben scrollen", "scroll hoch",
    "مرر للأعلى", "اطلع",
    "向上滚动", "往上滚", "上にスクロール",
}
_MULTILINGUAL_PAUSE = {
    "gaana roko", "music roko", "pause karo", "pausa", "pausar", "暂停", "一時停止", "وقف الموسيقى",
}
_MULTILINGUAL_NEXT = {
    "agla gaana", "next gaana", "siguiente canción", "siguiente cancion", "nächster song", "下一首", "次の曲",
}


def record_scroll_context(direction: str) -> None:
    global _LAST_SCROLL_DIR, _LAST_SCROLL_TS
    if direction in ("down", "up", "left", "right"):
        _LAST_SCROLL_DIR = direction
        _LAST_SCROLL_TS = time.monotonic()


def _reverse_direction(direction: str) -> str:
    return {"down": "up", "up": "down", "left": "right", "right": "left"}.get(direction, "up")


@dataclass(frozen=True)
class ReflexMatch:
    """Represents a deterministic single-step command that bypasses LLM latency."""

    action: str
    tool_name: str
    arguments: dict[str, Any]
    reply: str


def _clean_phrase(text: str) -> str:
    s = " ".join((text or "").strip().split())
    s = _LEADING_WAKE_RE.sub("", s).strip()
    s = re.sub(r"[.!?]+$", "", s).strip()
    s = _TRAILING_WAKE_RE.sub("", s).strip()
    s = re.sub(r"[.!?]+$", "", s).strip()
    return s


def is_stop_phrase(text: str, stop_words: list[str] | None = None) -> bool:
    """Return True if the spoken/typed text matches any configured voice stop phrase."""
    cleaned = _clean_phrase(text).lower()
    if not cleaned:
        return False
    words = stop_words if stop_words is not None else ["bas", "stop listening", "ruko", "ab mat suno", "bye"]
    normalized = {_clean_phrase(w).lower() for w in words if w and w.strip()}
    return cleaned in normalized


def match_reflex(text: str) -> ReflexMatch | None:
    """Match unambiguous 1-step voice/text commands for millisecond local execution."""
    raw = (text or "").strip()
    if not raw:
        return None

    phrase = _clean_phrase(raw)
    if not phrase or len(phrase) > 72:
        return None

    lower = phrase.lower()

    # Exact question reflexes before rejecting '?'
    if lower in {
        "what's playing",
        "what is playing",
        "what song is playing",
        "now playing",
        "what's this song",
    }:
        return ReflexMatch(
            action="now_playing",
            tool_name="control_media",
            arguments={"action": "now_playing"},
            reply="",
        )

    if _MULTI_ACTION_RE.search(lower):
        return None
    if " and " in lower and lower not in {"play and pause", "play pause"}:
        return None

    # 0. Numbered control badges & contextual scroll follow-ups (Opensky style)
    if lower in {"show numbers", "number controls", "label buttons", "show labels", "show control numbers"}:
        return ReflexMatch(
            action="show_numbers",
            tool_name="show_numbers",
            arguments={"max_elements": 24},
            reply="Numbered the visible controls, {title}.",
        )
    if lower in {"hide numbers", "clear numbers", "remove numbers", "hide labels"}:
        return ReflexMatch(
            action="hide_numbers",
            tool_name="hide_numbers",
            arguments={},
            reply="Cleared the numbered badges, {title}.",
        )
    num_click = re.fullmatch(r"(?:click|press|select|tap)\s+(?:number\s+)?#?(\d{1,2})", lower)
    if num_click:
        n = int(num_click.group(1))
        return ReflexMatch(
            action="click_number",
            tool_name="click_number",
            arguments={"number": n},
            reply=f"Clicked number {n}, {{title}}.",
        )

    wf_match = re.fullmatch(r"(?:run|start|execute)\s+workflow\s+([A-Za-z0-9 _.-]{1,40})", phrase, re.IGNORECASE)
    if wf_match:
        wf_name = wf_match.group(1).strip()
        return ReflexMatch(
            action="run_workflow",
            tool_name="run_workflow",
            arguments={"name": wf_name},
            reply=f"Ran workflow {wf_name}, {{title}}.",
        )

    if _LAST_SCROLL_DIR and (time.monotonic() - _LAST_SCROLL_TS) <= _SCROLL_FOLLOWUP_WINDOW_S:
        if lower in {"a little more", "scroll more", "more", "keep going", "again", "thoda aur"}:
            return ReflexMatch(
                action=f"scroll_{_LAST_SCROLL_DIR}",
                tool_name="scroll_screen",
                arguments={"direction": _LAST_SCROLL_DIR, "amount": 6},
                reply=f"Scrolled {_LAST_SCROLL_DIR} a bit more, {{title}}.",
            )
        if lower in {"scroll back", "go back up", "undo scroll", "wapas scroll"}:
            rev = _reverse_direction(_LAST_SCROLL_DIR)
            return ReflexMatch(
                action=f"scroll_{rev}",
                tool_name="scroll_screen",
                arguments={"direction": rev, "amount": 8},
                reply=f"Scrolled back {rev}, {{title}}.",
            )

    # 0b. Multilingual instant reflexes (Hindi/Hinglish, Spanish, French, German, Arabic, Chinese, Japanese)
    if lower in _MULTILINGUAL_SCROLL_DOWN:
        return ReflexMatch(
            action="scroll_down",
            tool_name="scroll_screen",
            arguments={"direction": "down", "amount": 8},
            reply="Scrolled down, {title}.",
        )
    if lower in _MULTILINGUAL_SCROLL_UP:
        return ReflexMatch(
            action="scroll_up",
            tool_name="scroll_screen",
            arguments={"direction": "up", "amount": 8},
            reply="Scrolled up, {title}.",
        )
    if lower in _MULTILINGUAL_PAUSE:
        return ReflexMatch(
            action="media_play_pause",
            tool_name="control_media",
            arguments={"action": "play_pause"},
            reply="Toggled playback, {title}.",
        )
    if lower in _MULTILINGUAL_NEXT:
        return ReflexMatch(
            action="media_next",
            tool_name="control_media",
            arguments={"action": "next"},
            reply="Skipped to the next track, {title}.",
        )

    # 1. Media playback controls
    if lower in {
        "pause",
        "pause music",
        "pause the music",
        "pause playback",
        "stop music",
        "stop the music",
        "resume",
        "resume music",
        "play music",
        "play pause",
        "play and pause",
    }:
        return ReflexMatch(
            action="media_play_pause",
            tool_name="control_media",
            arguments={"action": "play_pause"},
            reply="Toggled playback, {title}.",
        )
    if lower in {"next", "next song", "next track", "skip", "skip song", "skip track"}:
        return ReflexMatch(
            action="media_next",
            tool_name="control_media",
            arguments={"action": "next"},
            reply="Skipped to the next track, {title}.",
        )
    if lower in {
        "previous",
        "previous song",
        "previous track",
        "prev track",
        "last song",
        "go back a song",
    }:
        return ReflexMatch(
            action="media_previous",
            tool_name="control_media",
            arguments={"action": "previous"},
            reply="Back to the previous track, {title}.",
        )

    # 2. Volume controls
    if lower in {"mute", "mute volume", "mute audio", "mute sound"}:
        return ReflexMatch(
            action="volume_mute",
            tool_name="set_volume",
            arguments={"level": 0},
            reply="Muted, {title}.",
        )
    if lower in {"volume up", "turn volume up", "turn up volume", "turn up the volume", "louder"}:
        return ReflexMatch(
            action="volume_up",
            tool_name="set_volume",
            arguments={"delta": 12},
            reply="Volume raised, {title}.",
        )
    if lower in {
        "volume down",
        "turn volume down",
        "turn down volume",
        "turn down the volume",
        "quieter",
        "softer",
    }:
        return ReflexMatch(
            action="volume_down",
            tool_name="set_volume",
            arguments={"delta": -12},
            reply="Volume lowered, {title}.",
        )
    vol_match = re.fullmatch(
        r"(?:set\s+)?(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})(?:\s*%|\s*percent)?",
        lower,
    )
    if vol_match:
        lvl = max(0, min(100, int(vol_match.group(1))))
        return ReflexMatch(
            action="volume_set",
            tool_name="set_volume",
            arguments={"level": lvl},
            reply=f"Volume set to {lvl} percent, {{title}}.",
        )

    # 3. Scrolling & Page navigation
    scroll_match = re.fullmatch(
        r"scroll\s+(down|up|left|right)(?:\s+(?:a\s+bit|a\s+little|slightly|more|fast|far))?",
        lower,
    )
    if scroll_match:
        direction = scroll_match.group(1)
        amt = 14 if ("more" in lower or "fast" in lower or "far" in lower) else 4 if ("bit" in lower or "little" in lower or "slightly" in lower) else 8
        return ReflexMatch(
            action=f"scroll_{direction}",
            tool_name="scroll_screen",
            arguments={"direction": direction, "amount": amt},
            reply=f"Scrolled {direction}, {{title}}.",
        )

    if lower in {"page down", "scroll down a page"}:
        return ReflexMatch(
            action="page_down",
            tool_name="press_key",
            arguments={"key": "page_down"},
            reply="Paged down, {title}.",
        )
    if lower in {"page up", "scroll up a page"}:
        return ReflexMatch(
            action="page_up",
            tool_name="press_key",
            arguments={"key": "page_up"},
            reply="Paged up, {title}.",
        )

    # 4. Exact single key / common macOS shortcuts
    key_map: dict[str, tuple[str, list[str], str]] = {
        "press enter": ("return", [], "Pressed Enter, {title}."),
        "press return": ("return", [], "Pressed Return, {title}."),
        "hit enter": ("return", [], "Pressed Enter, {title}."),
        "press escape": ("escape", [], "Pressed Escape, {title}."),
        "press tab": ("tab", [], "Pressed Tab, {title}."),
        "press space": ("space", [], "Pressed Space, {title}."),
        "undo": ("z", ["command"], "Undone, {title}."),
        "undo that": ("z", ["command"], "Undone, {title}."),
        "copy that": ("c", ["command"], "Copied, {title}."),
        "paste that": ("v", ["command"], "Pasted, {title}."),
        "new tab": ("t", ["command"], "Opened a new tab, {title}."),
        "open a new tab": ("t", ["command"], "Opened a new tab, {title}."),
        "close tab": ("w", ["command"], "Closed the tab, {title}."),
        "close this tab": ("w", ["command"], "Closed the tab, {title}."),
        "refresh page": ("r", ["command"], "Refreshed, {title}."),
        "reload page": ("r", ["command"], "Reloaded, {title}."),
        "go back": ("[", ["command"], "Back one page, {title}."),
        "go forward": ("]", ["command"], "Forward one page, {title}."),
    }
    if lower in key_map:
        key, mods, reply = key_map[lower]
        return ReflexMatch(
            action=f"key_{lower.replace(' ', '_')}",
            tool_name="press_key",
            arguments={"key": key, "modifiers": mods},
            reply=reply,
        )

    # 5. Dark mode & lock screen
    if lower in {"toggle dark mode", "switch dark mode"}:
        return ReflexMatch(
            action="toggle_dark_mode",
            tool_name="toggle_dark_mode",
            arguments={},
            reply="Toggled Dark Mode, {title}.",
        )
    if lower in {"dark mode on", "enable dark mode", "turn on dark mode"}:
        return ReflexMatch(
            action="dark_mode_on",
            tool_name="toggle_dark_mode",
            arguments={"enabled": True},
            reply="Dark Mode enabled, {title}.",
        )
    if lower in {"dark mode off", "disable dark mode", "turn off dark mode", "light mode"}:
        return ReflexMatch(
            action="dark_mode_off",
            tool_name="toggle_dark_mode",
            arguments={"enabled": False},
            reply="Light appearance enabled, {title}.",
        )
    if lower in {"sleep screen", "sleep display", "turn off display", "turn off screen"}:
        return ReflexMatch(
            action="sleep_display",
            tool_name="sleep_display",
            arguments={},
            reply="Putting the display to sleep, {title}.",
        )

    # 5b. Window tiling ("move Chrome to the left half", "Safari right half", "maximize Opera GX")
    tile_pos_map = {
        "left half": "left_half",
        "left side": "left_half",
        "left": "left_half",
        "right half": "right_half",
        "right side": "right_half",
        "right": "right_half",
        "top half": "top_half",
        "bottom half": "bottom_half",
        "top left": "top_left",
        "top right": "top_right",
        "bottom left": "bottom_left",
        "bottom right": "bottom_right",
        "full screen": "maximize",
        "fullscreen": "maximize",
        "center": "center",
        "centre": "center",
    }
    max_match = re.fullmatch(
        r"(?:maximize|maximise|full\s*screen)\s+(?:the\s+)?(?:window|([A-Za-z][A-Za-z0-9 .+-]{0,30}))",
        phrase,
        re.IGNORECASE,
    )
    if max_match:
        app_target = (max_match.group(1) or "").strip()
        if app_target.lower() in {"this window", "window", "it", "screen"}:
            app_target = ""
        return ReflexMatch(
            action="arrange_window",
            tool_name="arrange_window",
            arguments={"position": "maximize", "app_name": app_target},
            reply=(f"Maximized {app_target}, {{title}}." if app_target else "Maximized the window, {title}."),
        )
    center_match = re.fullmatch(
        r"(?:center|centre)\s+(?:the\s+|this\s+)?(?:window|([A-Za-z][A-Za-z0-9 .+-]{0,30}))",
        phrase,
        re.IGNORECASE,
    )
    if center_match:
        app_target = (center_match.group(1) or "").strip()
        if app_target.lower() in {"this window", "window", "it"}:
            app_target = ""
        return ReflexMatch(
            action="arrange_window",
            tool_name="arrange_window",
            arguments={"position": "center", "app_name": app_target},
            reply=(f"Centered {app_target}, {{title}}." if app_target else "Centered the window, {title}."),
        )
    tile_match = re.fullmatch(
        r"(?:(?:move|put|snap|tile)\s+)?([A-Za-z][A-Za-z0-9 .+-]{0,28}?)\s+(?:to\s+(?:the\s+)?|on\s+(?:the\s+)?|in\s+(?:the\s+)?)?(left\s+half|right\s+half|top\s+half|bottom\s+half|left\s+side|right\s+side|top\s+left|top\s+right|bottom\s+left|bottom\s+right|center|centre)(?:\s+(?:of\s+the\s+screen|mein\s+kar\s+do|side))?",
        phrase,
        re.IGNORECASE,
    )
    if tile_match:
        raw_app = tile_match.group(1).strip()
        raw_pos = " ".join(tile_match.group(2).lower().split())
        pos = tile_pos_map.get(raw_pos)
        if pos and raw_app.lower() not in {"scroll", "go", "look", "click"}:
            app_target = "" if raw_app.lower() in {"window", "this window", "the window", "it"} else raw_app
            return ReflexMatch(
                action="arrange_window",
                tool_name="arrange_window",
                arguments={"position": pos, "app_name": app_target},
                reply=(f"Placed {app_target} on the {raw_pos}, {{title}}." if app_target else f"Placed the window on the {raw_pos}, {{title}}."),
            )

    # 6. Open / Launch named application (strictly unambiguous 1-3 word app names)
    open_match = re.fullmatch(
        r"(?:open|launch|switch\s+to|focus)\s+([A-Za-z][A-Za-z0-9 .+-]{0,36})",
        phrase,
        re.IGNORECASE,
    )
    if open_match:
        target = open_match.group(1).strip()
        target_words = [w.lower() for w in target.split()]
        if (
            1 <= len(target_words) <= 3
            and not any(w in _NON_APP_NOUNS for w in target_words)
            and "." not in target
        ):
            return ReflexMatch(
                action="open_app",
                tool_name="open_application",
                arguments={"app_name": target},
                reply=f"Opened {target}, {{title}}.",
            )

    # 7. Accessibility button click ("click Save", "press Submit button")
    click_match = re.fullmatch(
        r"(?:click|press)\s+(?:on\s+)?(?:the\s+)?([A-Za-z0-9][A-Za-z0-9 ._-]{0,32}?)(?:\s+button)?",
        phrase,
        re.IGNORECASE,
    )
    if click_match:
        label = click_match.group(1).strip()
        if label.lower() not in _NON_CLICK_TARGETS and len(label.split()) <= 4:
            return ReflexMatch(
                action="click_ui",
                tool_name="click_ui_element",
                arguments={"query": label},
                reply=f"Clicked {label}, {{title}}.",
            )

    return None


def execute_reflex(
    match: ReflexMatch,
    tools: ToolExecutor,
    user_title: str = "sir",
    ledger: DailyLedger | None = None,
) -> tuple[bool, str]:
    """Run a matched reflex immediately; return (handled, reply_text)."""
    t0 = time.monotonic()
    raw = tools.run(match.tool_name, dict(match.arguments))
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = {"raw": raw}

    if isinstance(parsed, dict) and parsed.get("aborted"):
        reason = parsed.get("reason", "human_override")
        if ledger is not None:
            ledger.record_reflex(match.action, match.tool_name, elapsed_ms, ok=False, note=reason)
        if "human" in str(reason):
            return True, f"Stepping back, {user_title}—you have the controls."
        return True, f"Halted right away, {user_title}."

    if isinstance(parsed, dict) and parsed.get("error"):
        # For missing AX button or nonexistent app name, let the full LLM inspect & handle it.
        if ledger is not None:
            ledger.record_reflex(
                match.action,
                match.tool_name,
                elapsed_ms,
                ok=False,
                note=str(parsed["error"])[:120],
            )
        return False, ""

    if ledger is not None:
        ledger.record_reflex(match.action, match.tool_name, elapsed_ms, ok=True)

    if match.tool_name == "scroll_screen":
        record_scroll_context(str(match.arguments.get("direction", "down")))

    if match.action == "show_numbers" and isinstance(parsed, dict):
        cnt = parsed.get("count", 0)
        return True, f"Labeled {cnt} controls, {user_title}. Say 'click' and a number."

    if match.action == "click_number" and isinstance(parsed, dict):
        lbl = parsed.get("label") or f"number {match.arguments.get('number')}"
        return True, f"Clicked {lbl}, {user_title}."

    if match.action == "run_workflow" and isinstance(parsed, dict):
        return True, f"Completed workflow '{parsed.get('workflow', match.arguments.get('name'))}' ({parsed.get('step_count', 0)} steps), {user_title}."

    if match.action == "now_playing" and isinstance(parsed, dict):
        track = parsed.get("track") or ""
        artist = parsed.get("artist") or ""
        player = parsed.get("app") or "your player"
        state = parsed.get("player_state") or parsed.get("state") or "playing"
        if track:
            by = f" by {artist}" if artist else ""
            return True, f"Currently {state} '{track}'{by} in {player}, {user_title}."
        return True, f"{player} reports {state}, {user_title}."

    if match.action == "media_play_pause" and isinstance(parsed, dict):
        state = parsed.get("player_state") or parsed.get("state")
        if state:
            if parsed.get("state_changed") is False:
                return True, f"Playback remained {state}, {user_title}."
            return True, f"Playback is now {state}, {user_title}."

    if match.action in ("volume_up", "volume_down", "volume_set", "volume_mute") and isinstance(parsed, dict) and "volume" in parsed:
        actual = parsed["volume"]
        if parsed.get("verified") is False:
            return True, f"Requested volume change, though macOS currently reports {actual} percent, {user_title}."
        return True, f"Volume is now {actual} percent, {user_title}."

    if match.action in ("toggle_dark_mode", "dark_mode_on", "dark_mode_off") and isinstance(parsed, dict) and "dark_mode" in parsed:
        label = "on" if parsed["dark_mode"] else "off"
        if parsed.get("verified") is False:
            return True, f"Tried to update appearance, though Dark Mode currently reports {label}, {user_title}."
        return True, f"Dark Mode is now {label}, {user_title}."

    if match.action == "arrange_window" and isinstance(parsed, dict):
        app_label = parsed.get("app") or "the window"
        pos_label = str(parsed.get("position", "")).replace("_", " ")
        if parsed.get("verified") is False:
            return True, f"Adjusted {app_label}, though macOS didn't settle at the exact {pos_label} bounds, {user_title}."
        return True, f"Placed {app_label} at {pos_label}, {user_title}."

    return True, match.reply.format(title=user_title)
