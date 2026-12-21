"""Dual-lane execution scheduler: concurrent background lane vs serialized screen lane."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jarvis.tools import ToolExecutor

SCREEN_LANE_TOOLS = {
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
    "press_key",
    "type_text",
    "scroll_screen",
    "auto_scroll_reels",
    "list_ui_elements",
    "click_ui_element",
    "type_in_ui_element",
    "calibrate_pointer",
    "arrange_window",
    "show_numbers",
    "click_number",
    "hide_numbers",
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
}


def classify_tool_lane(tool_name: str) -> str:
    """Return 'screen' for foreground GUI/DOM tools and 'background' for async-safe tools."""
    return "screen" if tool_name in SCREEN_LANE_TOOLS else "background"


class LaneScheduler:
    """Executes tool calls on a serialized screen lane and a concurrent background lane."""

    def __init__(self, max_background_workers: int = 4) -> None:
        self._screen_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(
            max_workers=max_background_workers,
            thread_name_prefix="jarvis-bg-lane",
        )

    def run_single(
        self, executor: ToolExecutor, tool_name: str, arguments: dict[str, Any]
    ) -> tuple[str, str]:
        """Run one tool in its appropriate lane and return (lane, json_result)."""
        lane = classify_tool_lane(tool_name)
        if lane == "screen":
            with self._screen_lock:
                return lane, executor.run(tool_name, arguments)
        return lane, executor.run(tool_name, arguments)

    def run_batch(
        self, executor: ToolExecutor, calls: list[tuple[str, dict[str, Any]]]
    ) -> list[tuple[str, str]]:
        """Run a batch of tool calls concurrently across lanes while preserving order.

        Background-lane tools execute in parallel in the worker pool while screen-lane
        tools share the serialized screen lock so GUI actions never race each other.
        """
        if len(calls) <= 1:
            return [self.run_single(executor, name, args) for name, args in calls]

        results: list[tuple[str, str] | None] = [None] * len(calls)
        bg_futures: list[tuple[int, Any]] = []

        for idx, (name, args) in enumerate(calls):
            if classify_tool_lane(name) == "background":
                fut = self._pool.submit(self.run_single, executor, name, args)
                bg_futures.append((idx, fut))
            else:
                results[idx] = self.run_single(executor, name, args)

        for idx, fut in bg_futures:
            results[idx] = fut.result()

        return [item if item is not None else ("background", "{}") for item in results]

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False)
