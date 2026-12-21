"""'Your Hands Win' HID activity & focus loss guard for JARVIS UI automation."""

from __future__ import annotations

import logging
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger(__name__)

DEFAULT_QUIET_SECONDS = 1.5
OWN_EVENT_SLACK_SECONDS = 0.04
OWN_SETTLE_SECONDS = 0.50
FOCUS_CHECK_INTERVAL_SECONDS = 0.05


@dataclass
class FocusSnapshot:
    """Snapshot of the active macOS application and focused AX element."""

    pid: int | None
    app_name: str
    focused_role: str = ""
    focused_title: str = ""


def _read_quartz_kind(kind: str) -> tuple[int, float]:
    """Return (session_event_count, seconds_since_last) across Quartz event types for kind."""
    import Quartz

    event_types_map = {
        "key": (Quartz.kCGEventKeyDown,),
        "click": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown),
        "scroll": (Quartz.kCGEventScrollWheel,),
    }
    types = event_types_map.get(kind, ())
    total_count = 0
    min_seconds = float("inf")
    state = Quartz.kCGEventSourceStateHIDSystemState
    for ev_type in types:
        count = int(Quartz.CGEventSourceCounterForEventType(state, ev_type))
        secs = float(Quartz.CGEventSourceSecondsSinceLastEventType(state, ev_type))
        total_count += count
        if secs < min_seconds:
            min_seconds = secs
    return total_count, min_seconds


def read_focus_snapshot() -> FocusSnapshot:
    """Inspect frontmost macOS app PID/name and focused Accessibility element safely."""
    try:
        import AppKit

        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return FocusSnapshot(pid=None, app_name="")
        pid = int(app.processIdentifier())
        app_name = str(app.localizedName() or "")
    except Exception:
        return FocusSnapshot(pid=None, app_name="")

    focused_role = ""
    focused_title = ""
    try:
        from jarvis.ui_control import _load_ax_functions, is_accessibility_trusted

        if is_accessibility_trusted(prompt=False):
            funcs = _load_ax_functions()
            app_el = funcs["AXUIElementCreateApplication"](pid)
            err, focused_el = funcs["AXUIElementCopyAttributeValue"](
                app_el, "AXFocusedUIElement", None
            )
            if err == 0 and focused_el is not None:
                r_err, role_val = funcs["AXUIElementCopyAttributeValue"](
                    focused_el, "AXRole", None
                )
                if r_err == 0 and role_val:
                    focused_role = str(role_val)
                for attr in ("AXTitle", "AXIdentifier", "AXDescription"):
                    t_err, title_val = funcs["AXUIElementCopyAttributeValue"](
                        focused_el, attr, None
                    )
                    if t_err == 0 and title_val:
                        focused_title = str(title_val)[:80]
                        break
    except Exception:
        pass

    return FocusSnapshot(
        pid=pid,
        app_name=app_name,
        focused_role=focused_role,
        focused_title=focused_title,
    )


class HandsGuard:
    """Tracks JARVIS's own synthetic HID posts so physical human input always takes priority."""

    def __init__(
        self,
        quiet_seconds: float = DEFAULT_QUIET_SECONDS,
        reader: Callable[[str], tuple[int, float]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.quiet_seconds = max(0.2, float(quiet_seconds))
        self._reader = reader or _read_quartz_kind
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._own_counts: dict[str, int] = {"key": 0, "click": 0, "scroll": 0}
        self._last_own_ts: dict[str, float] = {"key": -1.0, "click": -1.0, "scroll": -1.0}
        self._balance: dict[str, int | None] = {"key": None, "click": None, "scroll": None}
        self._last_foreign_ts: float = -1.0
        self._ignore_events_before: float = -1.0

    def reset(self) -> None:
        """Re-baseline HID counters at the start of a turn so the triggering hotkey never self-aborts."""
        now = self._clock()
        with self._lock:
            self._last_foreign_ts = -1.0
            self._ignore_events_before = now
            for kind in ("key", "click", "scroll"):
                try:
                    session_count, _ = self._reader(kind)
                    self._balance[kind] = session_count - self._own_counts[kind]
                except Exception:
                    self._balance[kind] = None

    def mark_own_event(self, kind: str, count: int = 1) -> None:
        """Record that JARVIS itself just posted `count` synthetic HID events of `kind`."""
        if kind not in self._own_counts:
            return
        with self._lock:
            self._reconcile_locked(kind)
            self._own_counts[kind] += max(1, int(count))
            self._last_own_ts[kind] = self._clock()

    def _reconcile_locked(self, kind: str) -> tuple[bool, str | None]:
        """Compare session HID counts + timestamps against JARVIS's own posts."""
        now = self._clock()
        try:
            session_count, secs_ago = self._reader(kind)
        except Exception:
            return False, None

        own_count = self._own_counts[kind]
        last_own = self._last_own_ts[kind]
        baseline = self._balance[kind]

        if baseline is None:
            self._balance[kind] = session_count - own_count
        else:
            expected_total = own_count + baseline
            in_flight = last_own >= 0 and (now - last_own) <= OWN_SETTLE_SECONDS
            if session_count > expected_total:
                delta = session_count - expected_total
                self._balance[kind] = baseline + delta
                self._last_foreign_ts = now
            elif not in_flight and session_count < expected_total:
                # Re-base if session dropped synthetic events (e.g. missing AX permission).
                self._balance[kind] = session_count - own_count

        # Recent event by timestamp is foreign unless it coincides with JARVIS's own post
        # or occurred before this turn's baseline reset.
        if 0.0 <= secs_ago <= self.quiet_seconds:
            event_ts = now - secs_ago
            matches_own = (
                last_own >= 0
                and abs(event_ts - last_own) <= OWN_EVENT_SLACK_SECONDS + 0.05
            )
            before_baseline = (
                self._ignore_events_before >= 0
                and event_ts <= self._ignore_events_before + 0.05
            )
            if not matches_own and not before_baseline:
                self._last_foreign_ts = max(self._last_foreign_ts, event_ts)

        if self._last_foreign_ts >= 0 and (now - self._last_foreign_ts) < self.quiet_seconds:
            reason = (
                "human_keyboard_override"
                if kind == "key"
                else "human_scroll_override"
                if kind == "scroll"
                else "human_mouse_override"
            )
            return True, reason
        return False, None

    def check_human_active(self, abort_event: threading.Event | None = None) -> dict[str, Any] | None:
        """Return an abort dict if human keyboard/click/scroll happened within the quiet window."""
        if abort_event is not None and abort_event.is_set():
            return {"aborted": True, "reason": "stopped_by_user"}

        if sys.platform == "win32" and self._reader is _read_quartz_kind:
            try:
                from jarvis.win_platform import win_human_idle_seconds

                if win_human_idle_seconds() < self.quiet_seconds:
                    if abort_event is not None:
                        abort_event.set()
                    return {
                        "aborted": True,
                        "reason": "human_input_override",
                        "quiet_window_s": self.quiet_seconds,
                    }
            except Exception:
                pass
            return None

        with self._lock:
            for kind in ("key", "click", "scroll"):
                active, reason = self._reconcile_locked(kind)
                if active and reason:
                    if abort_event is not None:
                        abort_event.set()
                    return {
                        "aborted": True,
                        "reason": reason,
                        "quiet_window_s": self.quiet_seconds,
                    }
        return None


_SHARED_GUARD: HandsGuard | None = None
_SHARED_GUARD_LOCK = threading.Lock()


def get_shared_hands_guard() -> HandsGuard:
    """Return process-wide shared HandsGuard instance."""
    global _SHARED_GUARD
    with _SHARED_GUARD_LOCK:
        if _SHARED_GUARD is None:
            _SHARED_GUARD = HandsGuard()
        return _SHARED_GUARD


def focus_changed(initial: FocusSnapshot, current: FocusSnapshot) -> bool:
    """Return True if frontmost application or focused element moved unexpectedly."""
    if initial.pid is not None and current.pid is not None and initial.pid != current.pid:
        return True
    if (
        initial.focused_role
        and current.focused_role
        and initial.focused_role != current.focused_role
    ):
        return True
    if (
        initial.focused_title
        and current.focused_title
        and initial.focused_title != current.focused_title
    ):
        return True
    return False
