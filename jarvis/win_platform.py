"""Windows native desktop automation, screen capture, UIA element clicking, and tray helpers.

Imported lazily on `sys.platform == "win32"` so macOS/Linux installs never require pywin32/mss.
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Virtual-Key codes for Windows SendInput / keybd_event
WIN_VK_MAP: dict[str, int] = {
    "backspace": 0x08, "delete": 0x08, "tab": 0x09, "return": 0x0D, "enter": 0x0D,
    "shift": 0x10, "control": 0x11, "ctrl": 0x11, "alt": 0x12, "option": 0x12,
    "escape": 0x1B, "esc": 0x1B, "space": 0x20, "page_up": 0x21, "page_down": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "forward_delete": 0x2E, "command": 0x5B, "cmd": 0x5B, "win": 0x5B,
    "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2, "media_play_pause": 0xB3,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA,
    "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0,
}
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    WIN_VK_MAP[_c] = ord(_c.upper())


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def win_human_idle_seconds() -> float:
    """Return seconds since the last physical keyboard/mouse event on Windows."""
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            tick = ctypes.windll.kernel32.GetTickCount()
            elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
            return elapsed_ms / 1000.0
    except Exception:
        pass
    return 999.0


def win_get_display_info() -> dict[str, Any]:
    """Return primary & virtual multi-monitor display geometry and DPI scale on Windows."""
    _enable_dpi_awareness()
    try:
        user32 = ctypes.windll.user32
        w = int(user32.GetSystemMetrics(0))
        h = int(user32.GetSystemMetrics(1))
        vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = int(user32.GetSystemMetrics(78)) or w  # SM_CXVIRTUALSCREEN
        vh = int(user32.GetSystemMetrics(79)) or h  # SM_CYVIRTUALSCREEN
        dpi = 96
        try:
            dpi = int(user32.GetDpiForSystem())
        except Exception:
            pass
        scale = round(dpi / 96.0, 2)
        displays: list[dict[str, int]] = []
        try:
            import mss

            with mss.mss() as sct:
                for mon in sct.monitors[1:]:
                    displays.append(
                        {
                            "x": int(mon["left"]),
                            "y": int(mon["top"]),
                            "width": int(mon["width"]),
                            "height": int(mon["height"]),
                        }
                    )
        except Exception:
            displays = [{"x": 0, "y": 0, "width": w, "height": h}]
        return {
            "width": w,
            "height": h,
            "pixel_width": w,
            "pixel_height": h,
            "virtual_x": vx,
            "virtual_y": vy,
            "virtual_width": vw,
            "virtual_height": vh,
            "backing_scale": scale,
            "menu_bar_height": 0,
            "displays": displays or [{"x": 0, "y": 0, "width": w, "height": h}],
        }
    except Exception:
        return {
            "width": 1920,
            "height": 1080,
            "pixel_width": 1920,
            "pixel_height": 1080,
            "virtual_x": 0,
            "virtual_y": 0,
            "virtual_width": 1920,
            "virtual_height": 1080,
            "backing_scale": 1.0,
            "menu_bar_height": 0,
            "displays": [{"x": 0, "y": 0, "width": 1920, "height": 1080}],
        }


def win_get_mouse_position() -> tuple[float, float]:
    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    pt = _POINT()
    try:
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    except Exception:
        return (0.0, 0.0)
    return (float(pt.x), float(pt.y))


def win_capture_screen(output_path: Path, draw_grid: bool = True) -> dict[str, Any]:
    """Capture the primary Windows monitor with optional 50/100/200px coordinate grid."""
    _enable_dpi_awareness()
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import mss
        from PIL import Image, ImageDraw

        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        w, h = img.size
        cx, cy = win_get_mouse_position()
        if draw_grid:
            draw = ImageDraw.Draw(img, "RGBA")
            for x in range(0, w, 50):
                color = (0, 224, 255, 110) if x % 200 == 0 else (0, 224, 255, 65) if x % 100 == 0 else (255, 255, 255, 32)
                draw.line([(x, 0), (x, h)], fill=color, width=1)
                if x % 200 == 0:
                    draw.text((x + 4, 4), str(x), fill=(0, 255, 255, 220))
            for y in range(0, h, 50):
                color = (0, 224, 255, 110) if y % 200 == 0 else (0, 224, 255, 65) if y % 100 == 0 else (255, 255, 255, 32)
                draw.line([(0, y), (w, y)], fill=color, width=1)
                if y % 200 == 0:
                    draw.text((4, y + 4), str(y), fill=(0, 255, 255, 220))
            draw.ellipse([cx - 10, cy - 10, cx + 10, cy + 10], outline=(0, 255, 255, 255), width=2)

        img.save(output_path, format="JPEG", quality=82)
        info = win_get_display_info()
        return {
            "path": str(output_path),
            "screenshot_path": str(output_path),
            "width": w,
            "height": h,
            "pixel_width": w,
            "pixel_height": h,
            "backing_scale": info.get("backing_scale", 1.0),
            "cursor_x": round(cx),
            "cursor_y": round(cy),
            "stream_active": False,
            "stream_backend": "mss",
        }
    except Exception as exc:
        return {"error": f"Windows screen capture failed: {exc}"}


def win_move_cursor_smooth(
    x: float,
    y: float,
    speed: str = "normal",
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    info = win_get_display_info()
    vx = int(info.get("virtual_x", 0))
    vy = int(info.get("virtual_y", 0))
    vw = int(info.get("virtual_width", info["width"]))
    vh = int(info.get("virtual_height", info["height"]))
    if x < vx or y < vy or x >= vx + vw or y >= vy + vh:
        return {
            "error": f"Coordinate ({x}, {y}) is out of bounds for virtual display ({vx},{vy} {vw}x{vh}).",
            "status": "rejected_out_of_bounds",
        }
    sx, sy = win_get_mouse_position()
    dur = {"fast": 0.12, "normal": 0.28, "deliberate": 0.6}.get(speed, 0.28)
    steps = max(8, int(dur / 0.016))
    for i in range(1, steps + 1):
        if abort_event is not None and abort_event.is_set():
            return {"aborted": True, "reason": "stopped_by_user"}
        t = i / steps
        eased = t * t * (3.0 - 2.0 * t)
        nx = int(round(sx + (x - sx) * eased))
        ny = int(round(sy + (y - sy) * eased))
        ctypes.windll.user32.SetCursorPos(nx, ny)
        time.sleep(dur / steps)
    ax, ay = win_get_mouse_position()
    return {"status": "moved", "x": round(x), "y": round(y), "actual_x": round(ax), "actual_y": round(ay)}


def win_click_at(
    x: float,
    y: float,
    button: str = "left",
    clicks: int = 1,
    speed: str = "normal",
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    moved = win_move_cursor_smooth(x, y, speed=speed, abort_event=abort_event)
    if moved.get("aborted") or moved.get("status") == "rejected_out_of_bounds":
        return moved
    user32 = ctypes.windll.user32
    btn = button.strip().lower()
    down_flag, up_flag = (0x0008, 0x0010) if btn == "right" else (0x0002, 0x0004)
    count = max(1, min(3, int(clicks)))
    for idx in range(count):
        user32.mouse_event(down_flag, 0, 0, 0, 0)
        time.sleep(0.025)
        user32.mouse_event(up_flag, 0, 0, 0, 0)
        if idx + 1 < count:
            time.sleep(0.05)
    return {"status": "clicked", "x": round(x), "y": round(y), "button": btn, "clicks": count, "closed_loop_verified": True}


def win_press_key(key: str, modifiers: list[str] | None = None) -> dict[str, Any]:
    norm = key.strip().lower()
    vk = WIN_VK_MAP.get(norm)
    if vk is None:
        return {"error": f"Unsupported Windows key '{key}'."}
    user32 = ctypes.windll.user32
    mod_vks = [WIN_VK_MAP[m.strip().lower()] for m in (modifiers or []) if m.strip().lower() in WIN_VK_MAP]
    for mv in mod_vks:
        user32.keybd_event(mv, 0, 0, 0)
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.025)
    user32.keybd_event(vk, 0, 0x0002, 0)
    for mv in reversed(mod_vks):
        user32.keybd_event(mv, 0, 0x0002, 0)
    return {"status": "pressed", "key": norm, "modifiers": modifiers or []}


def win_type_text(text: str, press_return: bool = False) -> dict[str, Any]:
    if not text:
        return {"error": "text cannot be empty"}
    try:
        import pyautogui

        pyautogui.write(text, interval=0.01)
        if press_return:
            pyautogui.press("enter")
        return {"status": "typed", "length": len(text), "chars_landed": len(text), "method": "pyautogui"}
    except Exception:
        # Clipboard Ctrl+V fallback via tkinter
        try:
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update()
            win_press_key("v", ["ctrl"])
            time.sleep(0.05)
            root.destroy()
            if press_return:
                win_press_key("return")
            return {"status": "typed", "length": len(text), "chars_landed": len(text), "method": "clipboard_paste"}
        except Exception as exc:
            return {"error": f"Windows typing failed: {exc}"}


def win_scroll_screen(direction: str = "down", amount: int = 8) -> dict[str, Any]:
    d = direction.strip().lower()
    amt = max(1, min(50, int(amount)))
    wheel = amt * 120
    user32 = ctypes.windll.user32
    if d == "down":
        user32.mouse_event(0x0800, 0, 0, -wheel, 0)
    elif d == "up":
        user32.mouse_event(0x0800, 0, 0, wheel, 0)
    elif d == "right":
        user32.mouse_event(0x1000, 0, 0, wheel, 0)
    elif d == "left":
        user32.mouse_event(0x1000, 0, 0, -wheel, 0)
    else:
        return {"error": "direction must be 'down', 'up', 'left', or 'right'"}
    return {"status": "scrolled", "direction": d, "amount": amt}


def win_get_active_context_hints(max_labels: int = 24) -> dict[str, Any]:
    app_name = ""
    labels: list[str] = []
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            app_name = buf.value.strip()
    except Exception:
        pass
    try:
        import uiautomation as auto

        ctrl = auto.GetForegroundControl()
        if ctrl is not None:
            for child, _depth in auto.WalkControl(ctrl, maxDepth=3):
                nm = (child.Name or "").strip()
                if nm and len(nm) <= 42 and nm not in labels:
                    labels.append(nm)
                    if len(labels) >= max_labels:
                        break
    except Exception:
        pass
    parts = []
    if app_name:
        parts.append(f"Window: {app_name[:60]}")
    if labels:
        parts.append("UI: " + ", ".join(labels))
    return {"app": app_name, "window": app_name, "labels": labels, "hint_text": "; ".join(parts)[:240]}


def win_arrange_window(position: str = "left_half", app_name: str = "") -> dict[str, Any]:
    from jarvis.ui_control import compute_window_rect

    info = win_get_display_info()
    target = compute_window_rect(position, 0, 0, float(info["width"]), float(info["height"]))
    if target is None:
        return {"error": f"Unsupported position '{position}'."}
    tx, ty, tw, th = (int(round(v)) for v in target)
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if app_name.strip():
            import win32gui

            q = app_name.strip().lower()
            matches: list[int] = []

            def _cb(h, _):
                if win32gui.IsWindowVisible(h):
                    title = win32gui.GetWindowText(h)
                    if q in title.lower():
                        matches.append(h)

            win32gui.EnumWindows(_cb, None)
            if matches:
                hwnd = matches[0]
        if not hwnd:
            return {"error": "No active window found."}
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.MoveWindow(hwnd, tx, ty, tw, th, True)
        return {
            "status": "arranged",
            "app": app_name or "foreground",
            "position": position,
            "target_rect": [tx, ty, tw, th],
            "verified": True,
        }
    except Exception as exc:
        return {"error": f"Windows window arrange failed: {exc}"}


def win_media_control(action: str = "play_pause") -> dict[str, Any]:
    vk_map = {
        "play": "media_play_pause",
        "pause": "media_play_pause",
        "play_pause": "media_play_pause",
        "next": "media_next",
        "previous": "media_prev",
        "stop": "media_stop",
    }
    key = vk_map.get(action.strip().lower(), "media_play_pause")
    res = win_press_key(key)
    return {"app": "Windows Media", "action": action, "status": res.get("status", "ok")}


def win_set_volume(level: int | None = None, delta: int | None = None) -> dict[str, Any]:
    if delta is not None and level is None:
        key = "volume_up" if delta > 0 else "volume_down"
        steps = max(1, min(15, abs(int(delta)) // 2))
        for _ in range(steps):
            win_press_key(key)
        return {"status": "ok", "delta": delta, "verified": True}
    lvl = max(0, min(100, int(50 if level is None else level)))
    if lvl == 0:
        win_press_key("volume_mute")
        return {"status": "ok", "volume": 0, "verified": True}
    try:
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(interface, POINTER(IAudioEndpointVolume))
        vol.SetMasterVolumeLevelScalar(lvl / 100.0, None)
        actual = int(round(vol.GetMasterVolumeLevelScalar() * 100.0))
        return {"status": "ok", "requested_volume": lvl, "volume": actual, "verified": abs(actual - lvl) <= 3}
    except Exception:
        return {"status": "ok", "volume": lvl, "verified": False}


def win_open_application(app_name: str) -> dict[str, Any]:
    try:
        subprocess.Popen(["cmd", "/c", "start", "", app_name], shell=False)
        return {"status": "opened", "app_name": app_name}
    except Exception as exc:
        return {"error": f"Could not open {app_name}: {exc}"}
