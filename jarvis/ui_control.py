"""macOS Accessibility, Screen Recording, UI tree reader, and Quartz pointer/keyboard control."""

from __future__ import annotations

import math
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jarvis.overlay import SkydiveOverlay

KEY_CODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
    "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
    "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49,
    "`": 50, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "f5": 96, "f6": 97, "f7": 98, "f3": 99, "f8": 100, "f9": 101,
    "f11": 103, "f10": 109, "f12": 111, "home": 115, "page_up": 116,
    "forward_delete": 117, "f4": 118, "end": 119, "f2": 120, "page_down": 121,
    "f1": 122, "left": 123, "right": 124, "down": 125, "up": 126,
}

INTERACTIVE_ROLES = {
    "AXButton",
    "AXLink",
    "AXTextField",
    "AXTextArea",
    "AXSearchField",
    "AXComboBox",
    "AXCheckBox",
    "AXRadioButton",
    "AXTab",
    "AXPopUpButton",
    "AXMenuItem",
    "AXMenuButton",
    "AXSlider",
    "AXStaticText",
    "AXImage",
    "AXDockItem",
    "AXRow",
}

SPEED_DURATIONS = {
    "fast": 0.14,
    "normal": 0.35,
    "deliberate": 0.70,
}

JARVIS_EVENT_TAG = 0x4A415256  # 'JARV' tag on synthetic events so CGEventTap ignores them


def is_accessibility_trusted(prompt: bool = False) -> bool:
    """Return True if macOS Accessibility permission is granted; optionally prompt user."""
    try:
        if not prompt:
            import ctypes
            import Quartz

            app_svc = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
            )
            app_svc.AXIsProcessTrusted.restype = ctypes.c_ubyte
            return bool(app_svc.AXIsProcessTrusted()) or bool(
                Quartz.CGPreflightPostEventAccess()
            )

        import Cocoa
        import objc

        bundle = Cocoa.NSBundle.bundleWithPath_(
            "/System/Library/Frameworks/ApplicationServices.framework"
        )
        funcs: dict[str, Any] = {}
        objc.loadBundleFunctions(bundle, funcs, [("AXIsProcessTrustedWithOptions", b"B@")])
        fn = funcs.get("AXIsProcessTrustedWithOptions")
        if fn is None:
            return False
        return bool(fn({"AXTrustedCheckOptionPrompt": True}))
    except Exception:
        return False


def has_screen_capture_permission() -> bool:
    """Return True if macOS Screen Recording permission is granted."""
    try:
        import Quartz

        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return False


def request_screen_capture_permission() -> bool:
    """Prompt the user for Screen Recording access if not yet granted."""
    try:
        import Quartz

        return bool(Quartz.CGRequestScreenCaptureAccess())
    except Exception:
        return False


_LAST_CAPTURE_INFO: dict[str, Any] = {}


def get_display_info() -> dict[str, Any]:
    """Return primary display logical points, Retina pixel dimensions, and backing scale."""
    logical_w, logical_h = 1440, 900
    pixel_w, pixel_h = 1440, 900
    backing_scale = 1.0
    displays: list[dict[str, Any]] = []

    try:
        import Cocoa
        import Quartz

        screens = list(Cocoa.NSScreen.screens() or [])
        main_id = Quartz.CGMainDisplayID()
        bounds = Quartz.CGDisplayBounds(main_id)
        if bounds.size.width > 0 and bounds.size.height > 0:
            logical_w = int(round(bounds.size.width))
            logical_h = int(round(bounds.size.height))

        mode = Quartz.CGDisplayCopyDisplayMode(main_id)
        if mode is not None:
            pw = int(Quartz.CGDisplayModeGetPixelWidth(mode))
            ph = int(Quartz.CGDisplayModeGetPixelHeight(mode))
            if pw > 0 and ph > 0:
                pixel_w, pixel_h = pw, ph

        menu_bar_height = 0.0
        if screens:
            primary = screens[0]
            backing_scale = float(primary.backingScaleFactor() or 1.0)
            primary_h = float(primary.frame().size.height)
            vis = primary.visibleFrame()
            menu_bar_height = max(
                0.0,
                round(primary_h - (float(vis.origin.y) + float(vis.size.height)), 1),
            )
            for idx, scr in enumerate(screens):
                sf = scr.frame()
                sc = float(scr.backingScaleFactor() or 1.0)
                # Convert AppKit bottom-left origin to Quartz top-left global origin.
                qx = float(sf.origin.x)
                qy = primary_h - (float(sf.origin.y) + float(sf.size.height)) if idx > 0 else 0.0
                sw = float(sf.size.width)
                sh = float(sf.size.height)
                displays.append(
                    {
                        "index": idx,
                        "is_primary": idx == 0,
                        "x": qx,
                        "y": qy,
                        "width": sw,
                        "height": sh,
                        "backing_scale": sc,
                        "pixel_width": int(round(sw * sc)) if idx > 0 else pixel_w,
                        "pixel_height": int(round(sh * sc)) if idx > 0 else pixel_h,
                    }
                )
        elif logical_w > 0:
            backing_scale = round(pixel_w / logical_w, 2) if pixel_w >= logical_w else 1.0

        if pixel_w == logical_w and backing_scale > 1.01:
            pixel_w = int(round(logical_w * backing_scale))
            pixel_h = int(round(logical_h * backing_scale))
    except Exception:
        pass

    scale_x = round(pixel_w / logical_w, 4) if logical_w > 0 else backing_scale
    scale_y = round(pixel_h / logical_h, 4) if logical_h > 0 else backing_scale
    if not displays:
        displays = [
            {
                "index": 0,
                "is_primary": True,
                "x": 0.0,
                "y": 0.0,
                "width": float(logical_w),
                "height": float(logical_h),
                "backing_scale": float(backing_scale),
                "pixel_width": int(pixel_w),
                "pixel_height": int(pixel_h),
            }
        ]
    return {
        "logical_width": logical_w,
        "logical_height": logical_h,
        "pixel_width": pixel_w,
        "pixel_height": pixel_h,
        "backing_scale": float(backing_scale),
        "scale_x": float(scale_x),
        "scale_y": float(scale_y),
        "menu_bar_height": locals().get("menu_bar_height", 0.0),
        "menu_bar_offset_y": 0.0,
        "displays": displays,
    }


def get_screen_size() -> tuple[int, int]:
    """Return logical (width, height) of the primary macOS display in points."""
    info = get_display_info()
    return int(info["logical_width"]), int(info["logical_height"])


def _point_in_displays(x: float, y: float, displays: list[dict[str, Any]], width: int, height: int) -> bool:
    """Return True if logical (x, y) lies inside at least one connected display."""
    if displays:
        for disp in displays:
            dx, dy = float(disp["x"]), float(disp["y"])
            dw, dh = float(disp["width"]), float(disp["height"])
            if dx <= x < dx + dw and dy <= y < dy + dh:
                return True
        return False
    return 0.0 <= x < float(width) and 0.0 <= y < float(height)


def _clamp_to_displays(x: float, y: float, displays: list[dict[str, Any]], width: int, height: int) -> tuple[float, float]:
    """Clamp Quartz coordinates cleanly across single or multiple displays."""
    for disp in displays:
        dx, dy = float(disp["x"]), float(disp["y"])
        dw, dh = float(disp["width"]), float(disp["height"])
        if dx <= x <= dx + dw and dy <= y <= dy + dh:
            return (
                max(dx + 1.0, min(dx + dw - 2.0, x)),
                max(dy + 1.0, min(dy + dh - 2.0, y)),
            )
    return (
        max(1.0, min(float(width - 2), x)),
        max(1.0, min(float(height - 2), y)),
    )


def _point_in_secondary_display(x: float, y: float, displays: list[dict[str, Any]]) -> bool:
    for disp in displays:
        if disp.get("is_primary"):
            continue
        dx, dy = float(disp["x"]), float(disp["y"])
        dw, dh = float(disp["width"]), float(disp["height"])
        if dx <= x <= dx + dw and dy <= y <= dy + dh:
            return True
    return False


def calibrate_coordinates(
    x: float,
    y: float,
    coordinate_space: str = "auto",
    image_width: float | None = None,
    image_height: float | None = None,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    display_info: dict[str, Any] | None = None,
    enforce_bounds: bool = False,
) -> dict[str, Any]:
    """Convert raw logical, Retina pixel, image-relative, or normalized coordinates into Quartz points."""
    info = display_info or get_display_info()
    logical_w = max(1.0, float(info["logical_width"]))
    logical_h = max(1.0, float(info["logical_height"]))
    pixel_w = max(logical_w, float(info.get("pixel_width") or logical_w))
    pixel_h = max(logical_h, float(info.get("pixel_height") or logical_h))
    backing_scale = max(1.0, float(info.get("backing_scale") or 1.0))
    scale_x = max(0.5, float(info.get("scale_x") or backing_scale))
    scale_y = max(0.5, float(info.get("scale_y") or backing_scale))
    displays = list(info.get("displays") or [])

    space = (coordinate_space or "auto").strip().lower()
    raw_x, raw_y = float(x), float(y)
    applied_sx, applied_sy = 1.0, 1.0
    space_used = "logical"
    lx, ly = raw_x, raw_y

    if space in ("normalized", "fraction", "unit"):
        lx = raw_x * logical_w
        ly = raw_y * logical_h
        applied_sx = 1.0 / logical_w
        applied_sy = 1.0 / logical_h
        space_used = "normalized"
    elif space in ("normalized_1000", "norm_1000", "norm1000", "1000"):
        lx = (raw_x / 1000.0) * logical_w
        ly = (raw_y / 1000.0) * logical_h
        applied_sx = 1000.0 / logical_w
        applied_sy = 1000.0 / logical_h
        space_used = "normalized_1000"
    elif space in ("pixels", "physical", "retina", "backing"):
        if image_width and image_height and float(image_width) > 0 and float(image_height) > 0:
            applied_sx = float(image_width) / logical_w
            applied_sy = float(image_height) / logical_h
        else:
            applied_sx = scale_x
            applied_sy = scale_y
        lx = raw_x / applied_sx
        ly = raw_y / applied_sy
        space_used = "pixels"
    elif space in ("logical", "points", "pt"):
        lx = raw_x
        ly = raw_y
        space_used = "logical"
    else:
        # Auto mode: honor explicit Retina image dimensions if provided, or convert
        # Retina pixel coordinates that exceed logical display dimensions instead of
        # silently clamping them to the bottom-right corner.
        if image_width and image_height and float(image_width) > 0 and float(image_height) > 0:
            iw, ih = float(image_width), float(image_height)
            if abs(iw - logical_w) > 2.0 or abs(ih - logical_h) > 2.0:
                applied_sx = iw / logical_w
                applied_sy = ih / logical_h
                lx = raw_x / applied_sx
                ly = raw_y / applied_sy
                space_used = "auto_image_scaled"
        elif (
            scale_x > 1.01
            and (raw_x > logical_w or raw_y > logical_h)
            and 0.0 <= raw_x <= pixel_w + 2.0
            and 0.0 <= raw_y <= pixel_h + 2.0
            and not _point_in_secondary_display(raw_x, raw_y, displays)
        ):
            applied_sx = scale_x
            applied_sy = scale_y
            lx = raw_x / applied_sx
            ly = raw_y / applied_sy
            space_used = "auto_retina_pixels"

    lx += float(offset_x)
    ly += float(offset_y)
    in_bounds = _point_in_displays(lx, ly, displays, int(logical_w), int(logical_h))
    bounds_error = ""
    if not in_bounds:
        bounds_error = (
            f"Coordinates ({raw_x:g}, {raw_y:g}) in '{space_used}' space resolve to "
            f"logical ({lx:.1f}, {ly:.1f}), which is outside display bounds "
            f"(0..{int(logical_w) - 1} x 0..{int(logical_h) - 1}). "
            "Use `see_screen` grid labels or `click_ui_element` instead of guessing out-of-bounds coordinates."
        )
        if enforce_bounds:
            raise ValueError(bounds_error)
    cx, cy = _clamp_to_displays(lx, ly, displays, int(logical_w), int(logical_h))
    return {
        "x": float(cx),
        "y": float(cy),
        "input_x": raw_x,
        "input_y": raw_y,
        "screen_width": int(logical_w),
        "screen_height": int(logical_h),
        "in_bounds": in_bounds,
        "bounds_error": bounds_error,
        "coordinate_space": space_used,
        "backing_scale": backing_scale,
        "scale_x": round(applied_sx, 4),
        "scale_y": round(applied_sy, 4),
        "offset_x": float(offset_x),
        "offset_y": float(offset_y),
    }


def get_mouse_position() -> tuple[float, float]:
    """Return current cursor (x, y) in top-left Quartz screen coordinates."""
    import Quartz

    ev = Quartz.CGEventCreate(None)
    pt = Quartz.CGEventGetLocation(ev)
    return float(pt.x), float(pt.y)


def _draw_grid_and_cursor_on_rep(
    width: int,
    height: int,
    draw_grid: bool = True,
    cursor_xy: tuple[float, float] | None = None,
    step: int = 200,
    mid_step: int = 100,
    minor_step: int = 50,
) -> None:
    """Draw 200pt/100pt/50pt logical coordinate ruler grid and live cursor crosshair onto current AppKit context."""
    import AppKit

    major_color = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.85, 1.0, 0.24)
    mid_color = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.85, 1.0, 0.11)
    tick_color = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.45, 0.95, 1.0, 0.55)
    bg_color = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.0, 0.0, 0.65)
    text_color = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.45, 0.95, 1.0, 0.96)
    mid_text_color = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.45, 0.95, 1.0, 0.80)
    major_attrs = {
        AppKit.NSFontAttributeName: AppKit.NSFont.monospacedSystemFontOfSize_weight_(10.0, AppKit.NSFontWeightBold),
        AppKit.NSForegroundColorAttributeName: text_color,
    }
    mid_attrs = {
        AppKit.NSFontAttributeName: AppKit.NSFont.monospacedSystemFontOfSize_weight_(9.0, AppKit.NSFontWeightMedium),
        AppKit.NSForegroundColorAttributeName: mid_text_color,
    }

    if draw_grid:
        tick_color.setStroke()
        for x in range(minor_step, width, minor_step):
            p = AppKit.NSBezierPath.bezierPath()
            p.setLineWidth_(1.0)
            p.moveToPoint_((x, height))
            p.lineToPoint_((x, height - (10 if x % mid_step == 0 else 6)))
            p.stroke()
        for y_top in range(minor_step, height, minor_step):
            y_appkit = height - y_top
            p = AppKit.NSBezierPath.bezierPath()
            p.setLineWidth_(1.0)
            p.moveToPoint_((0, y_appkit))
            p.lineToPoint_((10 if y_top % mid_step == 0 else 6, y_appkit))
            p.stroke()
            if y_top % mid_step != 0 and y_top >= height - minor_step:
                lbl = AppKit.NSString.stringWithString_(str(y_top))
                bg_color.setFill()
                AppKit.NSBezierPath.fillRect_(((7, y_appkit - 6), (26, 12)))
                lbl.drawAtPoint_withAttributes_((9, y_appkit - 5), mid_attrs)

        for x in range(mid_step, width, mid_step):
            is_major = (x % step == 0)
            (major_color if is_major else mid_color).setStroke()
            path = AppKit.NSBezierPath.bezierPath()
            path.setLineWidth_(1.0 if is_major else 0.75)
            path.moveToPoint_((x, 0))
            path.lineToPoint_((x, height))
            path.stroke()

            label = AppKit.NSString.stringWithString_(str(x))
            bg_color.setFill()
            if is_major:
                AppKit.NSBezierPath.fillRect_(((x + 2, height - 16), (34, 14)))
                label.drawAtPoint_withAttributes_((x + 4, height - 15), major_attrs)
            else:
                AppKit.NSBezierPath.fillRect_(((x + 2, height - 14), (28, 12)))
                label.drawAtPoint_withAttributes_((x + 4, height - 13), mid_attrs)

        for y_top in range(mid_step, height, mid_step):
            y_appkit = height - y_top
            is_major = (y_top % step == 0)
            (major_color if is_major else mid_color).setStroke()
            path = AppKit.NSBezierPath.bezierPath()
            path.setLineWidth_(1.0 if is_major else 0.75)
            path.moveToPoint_((0, y_appkit))
            path.lineToPoint_((width, y_appkit))
            path.stroke()

            label = AppKit.NSString.stringWithString_(str(y_top))
            bg_color.setFill()
            if is_major:
                AppKit.NSBezierPath.fillRect_(((2, y_appkit - 7), (32, 14)))
                label.drawAtPoint_withAttributes_((4, y_appkit - 6), major_attrs)
            else:
                AppKit.NSBezierPath.fillRect_(((2, y_appkit - 6), (26, 12)))
                label.drawAtPoint_withAttributes_((4, y_appkit - 5), mid_attrs)

    if cursor_xy is not None:
        cx_raw, cy_raw = float(cursor_xy[0]), float(cursor_xy[1])
        if 0.0 <= cx_raw <= width and 0.0 <= cy_raw <= height:
            cy_app = height - cy_raw
            ring_color = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.25, 0.25, 0.92)
            ring_color.setStroke()
            ring = AppKit.NSBezierPath.bezierPathWithOvalInRect_(((cx_raw - 9, cy_app - 9), (18, 18)))
            ring.setLineWidth_(1.8)
            ring.stroke()
            cross = AppKit.NSBezierPath.bezierPath()
            cross.setLineWidth_(1.4)
            cross.moveToPoint_((cx_raw - 13, cy_app))
            cross.lineToPoint_((cx_raw + 13, cy_app))
            cross.moveToPoint_((cx_raw, cy_app - 13))
            cross.lineToPoint_((cx_raw, cy_app + 13))
            cross.stroke()


def _overlay_coordinate_grid(
    image_path: Path,
    width: int,
    height: int,
    step: int = 200,
    mid_step: int = 100,
    minor_step: int = 50,
    cursor_xy: tuple[float, float] | None = None,
) -> None:
    """Draw 200pt major, 100pt mid gridlines, 50pt edge ticks, and cursor reticle onto a JPEG."""
    try:
        import AppKit

        img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(image_path))
        if img is None:
            return
        rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, width, height, 8, 4, True, False, AppKit.NSCalibratedRGBColorSpace, 0, 0
        )
        if rep is None:
            return
        ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
        if ctx is None:
            return
        AppKit.NSGraphicsContext.saveGraphicsState()
        AppKit.NSGraphicsContext.setCurrentContext_(ctx)
        img.drawInRect_fromRect_operation_fraction_(
            ((0, 0), (width, height)),
            AppKit.NSZeroRect,
            AppKit.NSCompositeCopy,
            1.0,
        )
        _draw_grid_and_cursor_on_rep(
            width,
            height,
            draw_grid=True,
            cursor_xy=cursor_xy,
            step=step,
            mid_step=mid_step,
            minor_step=minor_step,
        )
        AppKit.NSGraphicsContext.restoreGraphicsState()
        jpeg_data = rep.representationUsingType_properties_(
            AppKit.NSBitmapImageFileTypeJPEG,
            {AppKit.NSImageCompressionFactor: 0.78},
        )
        if jpeg_data is not None:
            jpeg_data.writeToFile_atomically_(str(image_path), True)
    except Exception:
        pass


def _capture_screen_oneshot(output_path: Path, draw_grid: bool = True) -> dict[str, Any]:
    """Fallback single-shot screen capture via macOS screencapture + sips when stream is offline."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    info = get_display_info()
    width = int(info["logical_width"])
    height = int(info["logical_height"])
    cursor_xy = get_mouse_position()
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_png = Path(tmp.name)

    try:
        proc = subprocess.run(
            ["/usr/sbin/screencapture", "-x", "-m", "-C", str(tmp_png)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0 or not tmp_png.exists():
            return {"error": proc.stderr.strip() or "Failed to capture screen."}

        subprocess.run(
            [
                "/usr/bin/sips",
                "-z",
                str(height),
                str(width),
                "-s",
                "format",
                "jpeg",
                "-s",
                "formatOptions",
                "75",
                "-s",
                "dpiWidth",
                "72",
                "-s",
                "dpiHeight",
                "72",
                str(tmp_png),
                "--out",
                str(output_path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        if draw_grid:
            _overlay_coordinate_grid(output_path, width, height, cursor_xy=cursor_xy)
        _LAST_CAPTURE_INFO.clear()
        _LAST_CAPTURE_INFO.update(
            {
                "path": str(output_path),
                "width": width,
                "height": height,
                "pixel_width": info["pixel_width"],
                "pixel_height": info["pixel_height"],
                "backing_scale": info["backing_scale"],
                "cursor_x": round(cursor_xy[0], 1),
                "cursor_y": round(cursor_xy[1], 1),
                "stream_active": False,
                "coordinate_space": "logical",
            }
        )
        return dict(_LAST_CAPTURE_INFO, status="captured")
    except Exception as exc:
        return {"error": f"Screen capture failed: {exc}"}
    finally:
        tmp_png.unlink(missing_ok=True)


def capture_screen(output_path: Path, draw_grid: bool = True, prefer_stream: bool = True) -> dict[str, Any]:
    """Return the latest 1:1 logical frame from the continuous live stream (or one-shot fallback)."""
    if not has_screen_capture_permission():
        return {
            "error": (
                "Screen Recording permission is required for JARVIS to see your screen. "
                "Enable JARVIS in System Settings -> Privacy & Security -> Screen Recording."
            ),
            "needs_screen_recording": True,
        }

    if prefer_stream:
        try:
            from jarvis.live_screen import get_shared_screen_stream

            stream = get_shared_screen_stream()
            if not stream.is_running:
                stream.start(mirror_path=output_path.parent / "live_frame.jpg")
            live_res = stream.capture_to_path(output_path, draw_grid=draw_grid)
            if live_res is not None:
                info = get_display_info()
                live_res.setdefault("pixel_width", info["pixel_width"])
                live_res.setdefault("pixel_height", info["pixel_height"])
                live_res.setdefault("backing_scale", info["backing_scale"])
                _LAST_CAPTURE_INFO.clear()
                _LAST_CAPTURE_INFO.update({k: v for k, v in live_res.items() if k != "status"})
                return live_res
        except Exception:
            pass

    return _capture_screen_oneshot(output_path, draw_grid=draw_grid)


def calibrate_pointer(
    probe: bool = False,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> dict[str, Any]:
    """Inspect Retina/menu-bar metrics and optionally verify zero-offset closed-loop cursor alignment."""
    info = get_display_info()
    stream_info: dict[str, Any] | None = None
    try:
        from jarvis.live_screen import get_shared_screen_stream

        stream_info = get_shared_screen_stream().status()
    except Exception:
        pass

    report: dict[str, Any] = {
        "status": "calibrated",
        "logical_width": info["logical_width"],
        "logical_height": info["logical_height"],
        "pixel_width": info["pixel_width"],
        "pixel_height": info["pixel_height"],
        "backing_scale": info["backing_scale"],
        "scale_x": info["scale_x"],
        "scale_y": info["scale_y"],
        "menu_bar_height": info.get("menu_bar_height", 0.0),
        "menu_bar_offset_y": info.get("menu_bar_offset_y", 0.0),
        "configured_offset": [float(offset_x), float(offset_y)],
        "last_capture": dict(_LAST_CAPTURE_INFO) if _LAST_CAPTURE_INFO else None,
        "live_stream": stream_info,
        "displays": info["displays"],
    }
    if probe and is_accessibility_trusted(prompt=False):
        import Quartz

        orig_x, orig_y = get_mouse_position()
        probe_x = round(info["logical_width"] * 0.5)
        probe_y = round(info["logical_height"] * 0.5)
        try:
            ev = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventMouseMoved, (probe_x, probe_y), Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.02)
            read_x, read_y = get_mouse_position()
            err_pt = round(math.hypot(read_x - probe_x, read_y - probe_y), 3)
            if err_pt > 0.5:
                Quartz.CGWarpMouseCursorPosition((probe_x, probe_y))
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                time.sleep(0.015)
                read_x, read_y = get_mouse_position()
                err_pt = round(math.hypot(read_x - probe_x, read_y - probe_y), 3)

            stream_readback: list[float] | None = None
            stream_err_pt: float | None = None
            try:
                from jarvis.live_screen import get_shared_screen_stream

                stream = get_shared_screen_stream()
                if stream.is_running:
                    frame = stream.wait_for_frame(after_seq=stream.latest_seq, timeout=0.35)
                    if frame is not None:
                        stream_readback = [round(frame.cursor_x, 2), round(frame.cursor_y, 2)]
                        stream_err_pt = round(
                            math.hypot(frame.cursor_x - probe_x, frame.cursor_y - probe_y), 3
                        )
            except Exception:
                pass

            report["probe"] = {
                "target": [probe_x, probe_y],
                "readback": [round(read_x, 2), round(read_y, 2)],
                "error_pt": err_pt,
                "menu_bar_offset_y": 0.0,
                "zero_offset_confirmed": err_pt <= 1.0,
                "stream_cursor_readback": stream_readback,
                "stream_error_pt": stream_err_pt,
            }
        finally:
            Quartz.CGWarpMouseCursorPosition((orig_x, orig_y))
            restore_ev = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventMouseMoved, (orig_x, orig_y), Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventSetIntegerValueField(
                restore_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG
            )
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, restore_ev)
    elif probe:
        report["probe"] = {"skipped": "Accessibility permission required for cursor readback probe."}
    return report


def _load_ax_functions() -> dict[str, Any]:
    import Cocoa
    import objc

    bundle = Cocoa.NSBundle.bundleWithPath_(
        "/System/Library/Frameworks/ApplicationServices.framework"
    )
    funcs: dict[str, Any] = {}
    objc.loadBundleFunctions(
        bundle,
        funcs,
        [
            ("AXUIElementCreateApplication", b"@i"),
            ("AXUIElementCopyAttributeValue", b"i@@o^@"),
            ("AXUIElementCopyActionNames", b"i@o^@"),
            ("AXUIElementPerformAction", b"i@@"),
            ("AXUIElementSetAttributeValue", b"i@@@"),
        ],
    )
    return funcs


def _resolve_target_application(funcs: dict[str, Any], app_name: str = "") -> tuple[Any, Any, str]:
    import Cocoa

    ws = Cocoa.NSWorkspace.sharedWorkspace()
    target_app = None
    if app_name.strip():
        needle = app_name.strip().lower()
        for app in ws.runningApplications():
            name = str(app.localizedName() or "")
            if needle == name.lower() or needle in name.lower():
                target_app = app
                break
        if target_app is not None:
            target_app.activateWithOptions_(Cocoa.NSApplicationActivateIgnoringOtherApps)
    if target_app is None:
        target_app = ws.frontmostApplication()
    if target_app is None:
        return None, None, ""

    resolved_name = str(target_app.localizedName() or "")
    app_el = funcs["AXUIElementCreateApplication"](int(target_app.processIdentifier()))
    # Hint Electron/Chromium apps to expose full accessibility tree.
    set_attr = funcs.get("AXUIElementSetAttributeValue")
    if set_attr is not None:
        try:
            set_attr(app_el, "AXManualAccessibility", True)
            set_attr(app_el, "AXEnhancedUserInterface", True)
        except Exception:
            pass
    return target_app, app_el, resolved_name


def _collect_ax_nodes(
    funcs: dict[str, Any],
    app_el: Any,
    max_elements: int = 80,
    max_visited: int = 1200,
    include_menubar: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    copy_attr = funcs["AXUIElementCopyAttributeValue"]
    copy_actions = funcs["AXUIElementCopyActionNames"]

    roots: list[Any] = []
    win_title = ""
    err, win = copy_attr(app_el, "AXFocusedWindow", None)
    if err != 0 or win is None:
        err, win = copy_attr(app_el, "AXMainWindow", None)
    if err == 0 and win is not None:
        _, title_val = copy_attr(win, "AXTitle", None)
        win_title = str(title_val or "")
        roots.append(win)

    if include_menubar:
        mb_err, menubar = copy_attr(app_el, "AXMenuBar", None)
        if mb_err == 0 and menubar is not None:
            roots.append(menubar)

    if not roots:
        # Windowless system UI apps like macOS Dock expose children directly under app_el.
        roots.append(app_el)

    items: list[dict[str, Any]] = []
    queue: list[tuple[Any, int]] = [(r, 0) for r in roots]
    visited = 0

    while queue and len(items) < max_elements and visited < max_visited:
        node, depth = queue.pop(0)
        visited += 1

        _, role = copy_attr(node, "AXRole", None)
        role_str = str(role or "")
        short_role = role_str.replace("AX", "")
        if role_str in INTERACTIVE_ROLES or role_str == "AXMenuBarItem":
            label = _read_ax_label(copy_attr, node)
            rect = _read_ax_rect(copy_attr, node)
            if label and rect is not None:
                x, y, w, h = rect
                if w >= 4 and h >= 4:
                    a_err, action_names = copy_actions(node, None)
                    actions = [str(a) for a in (action_names or [])] if a_err == 0 else []
                    items.append(
                        {
                            "node": node,
                            "role": short_role,
                            "label": label[:120],
                            "center_x": round(x + w / 2.0),
                            "center_y": round(y + h / 2.0),
                            "w": round(w),
                            "h": round(h),
                            "actions": actions,
                        }
                    )

        if depth < 12:
            c_err, children = copy_attr(node, "AXChildren", None)
            if c_err == 0 and children:
                for child in children[:60]:
                    queue.append((child, depth + 1))

    return win_title, items


def score_element_match(
    query: str,
    label: str,
    role: str,
    role_filter: str = "",
) -> float:
    """Score how well an AX element's label/role matches a natural-language query."""
    q = query.strip().lower()
    lbl = label.strip().lower()
    if not q or not lbl:
        return 0.0

    rf = role_filter.strip().lower().removeprefix("ax")
    r = role.strip().lower().removeprefix("ax")
    if rf and rf != r and rf not in r:
        return 0.0

    score = 0.0
    if q == lbl:
        score = 100.0
    elif lbl.startswith(q):
        score = 88.0
    elif q in lbl:
        score = 76.0
    else:
        q_tokens = set(re.findall(r"[a-z0-9]+", q))
        l_tokens = set(re.findall(r"[a-z0-9]+", lbl))
        if q_tokens and l_tokens:
            overlap = len(q_tokens & l_tokens) / len(q_tokens)
            if overlap >= 0.5:
                score = 25.0 + 40.0 * overlap

    if score <= 0.0:
        return 0.0

    # Prefer truly actionable controls over passive StaticText labels.
    if r in ("button", "link", "menuitem", "menubaritem", "tab", "checkbox", "radiobutton", "dockitem", "row"):
        score += 6.0
    elif r in ("textfield", "searchfield", "textarea", "combobox"):
        score += 5.0
    elif r == "statictext":
        score -= 8.0
    return score


def get_frontmost_ui_elements(
    max_elements: int = 60,
    filter_text: str = "",
    role: str = "",
    app_name: str = "",
) -> dict[str, Any]:
    """Read clickable/visible UI elements & logical coordinates from the frontmost or named app."""
    if not is_accessibility_trusted(prompt=False):
        return {"error": "Accessibility permission required to inspect UI elements."}

    try:
        funcs = _load_ax_functions()
        _, app_el, resolved_app = _resolve_target_application(funcs, app_name=app_name)
        if app_el is None:
            return {"error": "No matching running application found."}

        win_title, raw_items = _collect_ax_nodes(
            funcs,
            app_el,
            max_elements=140 if (filter_text or role) else max_elements,
            include_menubar=bool(filter_text or role),
        )
        results: list[dict[str, Any]] = []
        for item in raw_items:
            if filter_text or role:
                if filter_text and score_element_match(filter_text, item["label"], item["role"], role) <= 0:
                    continue
                if not filter_text and role and role.lower().removeprefix("ax") not in item["role"].lower():
                    continue
            results.append(
                {
                    "role": item["role"],
                    "label": item["label"][:90],
                    "center_x": item["center_x"],
                    "center_y": item["center_y"],
                    "w": item["w"],
                    "h": item["h"],
                }
            )
            if len(results) >= max_elements:
                break

        return {
            "app": resolved_app,
            "window": win_title,
            "elements": results,
        }
    except Exception as exc:
        return {"error": f"UI inspection failed: {exc}"}


def click_ui_element(
    query: str,
    role: str = "",
    app_name: str = "",
    double_click: bool = False,
    overlay: SkydiveOverlay | None = None,
    speed: str = "normal",
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Find a UI element by name/label in the AX tree and click/press it."""
    if not is_accessibility_trusted(prompt=False):
        return {
            "error": "Accessibility permission is required to click UI elements.",
            "needs_accessibility": True,
        }
    if not query.strip():
        return {"error": "Element query name cannot be empty."}

    try:
        funcs = _load_ax_functions()
        _, app_el, resolved_app = _resolve_target_application(funcs, app_name=app_name)
        if app_el is None:
            return {"error": "No matching running application found."}

        _, items = _collect_ax_nodes(
            funcs, app_el, max_elements=160, max_visited=1600, include_menubar=True
        )
        best_item: dict[str, Any] | None = None
        best_score = 0.0
        for item in items:
            sc = score_element_match(query, item["label"], item["role"], role)
            if sc > best_score:
                best_score = sc
                best_item = item

        if best_item is None or best_score < 20.0:
            sample = [f"{i['role']}:{i['label']}" for i in items[:15]]
            return {
                "error": f"No UI element matching '{query}' found in {resolved_app}.",
                "available_sample": sample,
            }

        cx, cy = float(best_item["center_x"]), float(best_item["center_y"])
        label = best_item["label"]
        from jarvis.hands_guard import get_shared_hands_guard

        guard = get_shared_hands_guard()
        human_active = guard.check_human_active(abort_event=abort_event)
        if human_active is not None:
            return human_active

        moved = move_cursor_smooth(
            cx,
            cy,
            overlay=overlay,
            speed=speed,
            label=label[:28],
            abort_event=abort_event,
            coordinate_space="logical",
        )
        if moved.get("aborted"):
            return moved

        if overlay is not None:
            overlay.pulse_click(cx, cy)

        # Prefer native AXPress for single clicks when supported, falling back to Quartz click.
        if not double_click and "AXPress" in best_item.get("actions", []):
            perform = funcs["AXUIElementPerformAction"]
            guard.mark_own_event("click", 1)
            err = perform(best_item["node"], "AXPress")
            if err == 0:
                return {
                    "status": "pressed_element",
                    "method": "AXPress",
                    "app": resolved_app,
                    "role": best_item["role"],
                    "label": label,
                    "x": round(cx),
                    "y": round(cy),
                }

        clicked = click_at(
            cx,
            cy,
            button="left",
            clicks=2 if double_click else 1,
            overlay=overlay,
            speed="fast",
            label=label[:28],
            abort_event=abort_event,
            coordinate_space="logical",
        )
        if clicked.get("aborted"):
            return clicked
        return {
            "status": "clicked_element",
            "method": "CGEvent",
            "app": resolved_app,
            "role": best_item["role"],
            "label": label,
            "x": round(cx),
            "y": round(cy),
        }
    except Exception as exc:
        return {"error": f"Element click failed: {exc}"}


def type_in_ui_element(
    query: str,
    text: str,
    app_name: str = "",
    press_return: bool = False,
    clear_first: bool = True,
    overlay: SkydiveOverlay | None = None,
    speed: str = "normal",
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Find a text/search input element by name, focus it, and type text into it."""
    if not is_accessibility_trusted(prompt=False):
        return {
            "error": "Accessibility permission is required to focus and type in UI elements.",
            "needs_accessibility": True,
        }
    if not text:
        return {"error": "text cannot be empty"}

    try:
        funcs = _load_ax_functions()
        _, app_el, resolved_app = _resolve_target_application(funcs, app_name=app_name)
        if app_el is None:
            return {"error": "No matching running application found."}

        _, items = _collect_ax_nodes(
            funcs, app_el, max_elements=160, max_visited=1600, include_menubar=False
        )
        input_roles = {"TextField", "SearchField", "TextArea", "ComboBox"}
        best_item: dict[str, Any] | None = None
        best_score = 0.0
        for item in items:
            if item["role"] not in input_roles:
                continue
            sc = score_element_match(query, item["label"], item["role"])
            if sc > best_score:
                best_score = sc
                best_item = item

        # Fallback: allow any role matching query if input role label wasn't tagged cleanly.
        if best_item is None or best_score < 20.0:
            for item in items:
                sc = score_element_match(query, item["label"], item["role"])
                if sc > best_score:
                    best_score = sc
                    best_item = item

        if best_item is None or best_score < 20.0:
            return {"error": f"No input element matching '{query}' found in {resolved_app}."}

        cx, cy = float(best_item["center_x"]), float(best_item["center_y"])
        clicked = click_at(
            cx,
            cy,
            overlay=overlay,
            speed=speed,
            label=best_item["label"][:28],
            abort_event=abort_event,
            coordinate_space="logical",
        )
        if clicked.get("aborted"):
            return clicked

        set_attr = funcs.get("AXUIElementSetAttributeValue")
        if set_attr is not None:
            try:
                set_attr(best_item["node"], "AXFocused", True)
            except Exception:
                pass

        if clear_first:
            k1 = press_key("a", modifiers=["command"], abort_event=abort_event)
            if k1.get("aborted"):
                return k1
            time.sleep(0.03)
            k2 = press_key("delete", abort_event=abort_event)
            if k2.get("aborted"):
                return k2
            time.sleep(0.03)

        typed = type_text(text, press_return=press_return, abort_event=abort_event)
        if typed.get("aborted"):
            return typed
        return {
            "status": "typed_in_element",
            "app": resolved_app,
            "role": best_item["role"],
            "label": best_item["label"],
            "length": typed.get("length", len(text)),
            "pressed_return": press_return,
        }
    except Exception as exc:
        return {"error": f"Typing in element failed: {exc}"}


def _read_ax_label(copy_attr: Any, node: Any) -> str:
    for attr in ("AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue", "AXIdentifier"):
        err, val = copy_attr(node, attr, None)
        if err == 0 and val is not None:
            text = str(val).strip()
            if text and not text.startswith("<AX"):
                return text
    return ""


def _read_ax_rect(copy_attr: Any, node: Any) -> tuple[float, float, float, float] | None:
    err_p, pos = copy_attr(node, "AXPosition", None)
    err_s, sz = copy_attr(node, "AXSize", None)
    if err_p != 0 or err_s != 0 or pos is None or sz is None:
        return None
    m_pos = re.search(r"x:([-\d.]+)\s+y:([-\d.]+)", str(pos))
    m_sz = re.search(r"w:([-\d.]+)\s+h:([-\d.]+)", str(sz))
    if not m_pos or not m_sz:
        return None
    return (
        float(m_pos.group(1)),
        float(m_pos.group(2)),
        float(m_sz.group(1)),
        float(m_sz.group(2)),
    )


def move_cursor_smooth(
    x: float,
    y: float,
    overlay: SkydiveOverlay | None = None,
    speed: str = "normal",
    label: str = "",
    abort_event: threading.Event | None = None,
    coordinate_space: str = "auto",
    image_width: float | None = None,
    image_height: float | None = None,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> dict[str, Any]:
    """Smoothly glide JARVIS's pointer & cursor to calibrated (x, y), pausing if user grabs mouse."""
    import Quartz
    from jarvis.hands_guard import get_shared_hands_guard

    cal = calibrate_coordinates(
        x,
        y,
        coordinate_space=coordinate_space,
        image_width=image_width,
        image_height=image_height,
        offset_x=offset_x,
        offset_y=offset_y,
    )
    if not cal["in_bounds"]:
        return {
            "error": cal["bounds_error"],
            "status": "rejected_out_of_bounds",
            "input_x": cal["input_x"],
            "input_y": cal["input_y"],
            "coordinate_space": cal["coordinate_space"],
            "screen_width": cal["screen_width"],
            "screen_height": cal["screen_height"],
        }

    guard = get_shared_hands_guard()
    human_active = guard.check_human_active(abort_event=abort_event)
    if human_active is not None:
        return human_active
    tx, ty = float(cal["x"]), float(cal["y"])
    sx, sy = get_mouse_position()

    duration = SPEED_DURATIONS.get(speed, 0.35)
    steps = max(8, int(duration / 0.016))
    prev_x, prev_y = sx, sy
    prev_prev_x, prev_prev_y = sx, sy

    for i in range(1, steps + 1):
        if abort_event is not None and abort_event.is_set():
            return {"aborted": True, "reason": "stopped_by_user"}

        # Detect physical human mouse takeover between animation frames while tolerating
        # one-frame HID lag on long diagonal moves.
        cur_x, cur_y = get_mouse_position()
        d_prev = math.hypot(cur_x - prev_x, cur_y - prev_y)
        d_prev_prev = math.hypot(cur_x - prev_prev_x, cur_y - prev_prev_y)
        if i > 2 and min(d_prev, d_prev_prev) > 45.0:
            if abort_event is not None:
                abort_event.set()
            return {"aborted": True, "reason": "human_mouse_override"}

        t = i / steps
        eased = t * t * (3.0 - 2.0 * t)
        nx = sx + (tx - sx) * eased
        ny = sy + (ty - sy) * eased

        ev = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventMouseMoved, (nx, ny), Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        if overlay is not None:
            overlay.show_pointer(nx, ny, label=label if i == steps else "")
        prev_prev_x, prev_prev_y = prev_x, prev_y
        prev_x, prev_y = nx, ny
        time.sleep(duration / steps)

    # Final exact settle + cursor readback verification against Quartz logical coordinates.
    settle_ev = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventMouseMoved, (tx, ty), Quartz.kCGMouseButtonLeft
    )
    Quartz.CGEventSetIntegerValueField(settle_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, settle_ev)
    time.sleep(0.015)
    actual_x, actual_y = get_mouse_position()
    if math.hypot(actual_x - tx, actual_y - ty) > 1.5:
        Quartz.CGWarpMouseCursorPosition((tx, ty))
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, settle_ev)
        time.sleep(0.01)
        actual_x, actual_y = get_mouse_position()

    return {
        "status": "moved",
        "x": round(tx),
        "y": round(ty),
        "input_x": round(cal["input_x"], 2),
        "input_y": round(cal["input_y"], 2),
        "coordinate_space": cal["coordinate_space"],
        "backing_scale": cal["backing_scale"],
        "actual_x": round(actual_x, 1),
        "actual_y": round(actual_y, 1),
    }


def click_at(
    x: float,
    y: float,
    button: str = "left",
    clicks: int = 1,
    overlay: SkydiveOverlay | None = None,
    speed: str = "normal",
    label: str = "",
    abort_event: threading.Event | None = None,
    coordinate_space: str = "auto",
    image_width: float | None = None,
    image_height: float | None = None,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> dict[str, Any]:
    """Calibrate Retina/image coordinates to Quartz logical points, glide there, and click."""
    import Quartz

    cal = calibrate_coordinates(
        x,
        y,
        coordinate_space=coordinate_space,
        image_width=image_width,
        image_height=image_height,
        offset_x=offset_x,
        offset_y=offset_y,
    )
    if not cal["in_bounds"]:
        return {
            "error": cal["bounds_error"],
            "status": "rejected_out_of_bounds",
            "input_x": cal["input_x"],
            "input_y": cal["input_y"],
            "coordinate_space": cal["coordinate_space"],
            "screen_width": cal["screen_width"],
            "screen_height": cal["screen_height"],
        }
    tx, ty = float(cal["x"]), float(cal["y"])
    stream = None
    pre_seq = 0
    try:
        from jarvis.live_screen import get_shared_screen_stream, verify_cursor_convergence

        stream = get_shared_screen_stream()
        pre_seq = stream.latest_seq
    except Exception:
        verify_cursor_convergence = None  # type: ignore[assignment]

    moved = move_cursor_smooth(
        tx,
        ty,
        overlay=overlay,
        speed=speed,
        label=label,
        abort_event=abort_event,
        coordinate_space="logical",
    )
    if moved.get("aborted"):
        return moved

    tx, ty = float(moved["x"]), float(moved["y"])
    verification: dict[str, Any] = {"closed_loop_verified": True, "cursor_error_pt": 0.0}
    if verify_cursor_convergence is not None:
        verification = verify_cursor_convergence(tx, ty, stream=stream, pre_seq=pre_seq)
        if not verification["closed_loop_verified"]:
            return {
                "error": (
                    f"Closed-loop cursor verification failed: cursor settled at "
                    f"({verification['actual_x']}, {verification['actual_y']}) instead of ({round(tx)}, {round(ty)})."
                ),
                "aborted": True,
                "reason": "cursor_drift_detected",
                **verification,
            }
        tx, ty = float(verification["actual_x"]), float(verification["actual_y"])

    btn_norm = button.strip().lower()
    if btn_norm == "right":
        down_type = Quartz.kCGEventRightMouseDown
        up_type = Quartz.kCGEventRightMouseUp
        cg_btn = Quartz.kCGMouseButtonRight
    else:
        down_type = Quartz.kCGEventLeftMouseDown
        up_type = Quartz.kCGEventLeftMouseUp
        cg_btn = Quartz.kCGMouseButtonLeft

    click_count = max(1, min(3, int(clicks)))
    if overlay is not None:
        overlay.pulse_click(tx, ty)

    time.sleep(0.02)
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    for idx in range(1, click_count + 1):
        human_active = get_shared_hands_guard().check_human_active(abort_event=abort_event)
        if human_active is not None:
            return human_active
        down_ev = Quartz.CGEventCreateMouseEvent(src, down_type, (tx, ty), cg_btn)
        up_ev = Quartz.CGEventCreateMouseEvent(src, up_type, (tx, ty), cg_btn)
        Quartz.CGEventSetIntegerValueField(down_ev, Quartz.kCGMouseEventClickState, idx)
        Quartz.CGEventSetIntegerValueField(up_ev, Quartz.kCGMouseEventClickState, idx)
        Quartz.CGEventSetIntegerValueField(down_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        Quartz.CGEventSetIntegerValueField(up_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        get_shared_hands_guard().mark_own_event("click", 2)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down_ev)
        time.sleep(0.03)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)
        if idx < click_count:
            time.sleep(0.06)

    return {
        "status": "clicked",
        "x": round(tx),
        "y": round(ty),
        "input_x": round(cal["input_x"], 2),
        "input_y": round(cal["input_y"], 2),
        "coordinate_space": cal["coordinate_space"],
        "backing_scale": cal["backing_scale"],
        "button": btn_norm,
        "clicks": click_count,
        "closed_loop_verified": verification.get("closed_loop_verified", True),
        "cursor_error_pt": verification.get("cursor_error_pt", 0.0),
        "live_frame_seq": verification.get("live_frame_seq"),
        "live_cursor_error_pt": verification.get("live_cursor_error_pt"),
    }


def drag_mouse(
    from_x: float,
    from_y: float,
    to_x: float,
    to_y: float,
    overlay: SkydiveOverlay | None = None,
    speed: str = "normal",
    abort_event: threading.Event | None = None,
    coordinate_space: str = "auto",
    image_width: float | None = None,
    image_height: float | None = None,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> dict[str, Any]:
    """Smoothly drag with left mouse button from calibrated (from_x, from_y) to (to_x, to_y)."""
    import Quartz

    start_cal = calibrate_coordinates(
        from_x,
        from_y,
        coordinate_space=coordinate_space,
        image_width=image_width,
        image_height=image_height,
        offset_x=offset_x,
        offset_y=offset_y,
    )
    end_cal = calibrate_coordinates(
        to_x,
        to_y,
        coordinate_space=coordinate_space,
        image_width=image_width,
        image_height=image_height,
        offset_x=offset_x,
        offset_y=offset_y,
    )
    moved = move_cursor_smooth(
        start_cal["x"],
        start_cal["y"],
        overlay=overlay,
        speed=speed,
        abort_event=abort_event,
        coordinate_space="logical",
    )
    if moved.get("aborted"):
        return moved

    sx, sy = float(moved["x"]), float(moved["y"])
    tx, ty = float(end_cal["x"]), float(end_cal["y"])

    down_ev = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseDown, (sx, sy), Quartz.kCGMouseButtonLeft
    )
    Quartz.CGEventSetIntegerValueField(down_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
    get_shared_hands_guard().mark_own_event("click", 1)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down_ev)

    steps = 18
    for i in range(1, steps + 1):
        if abort_event is not None and abort_event.is_set():
            up_ev = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventLeftMouseUp, (sx, sy), Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventSetIntegerValueField(up_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)
            return {"aborted": True, "reason": "stopped_by_user"}
        t = i / steps
        nx = sx + (tx - sx) * t
        ny = sy + (ty - sy) * t
        drag_ev = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseDragged, (nx, ny), Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventSetIntegerValueField(drag_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, drag_ev)
        if overlay is not None:
            overlay.show_pointer(nx, ny)
        time.sleep(0.018)

    up_ev = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseUp, (tx, ty), Quartz.kCGMouseButtonLeft
    )
    Quartz.CGEventSetIntegerValueField(up_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
    get_shared_hands_guard().mark_own_event("click", 1)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)
    return {
        "status": "dragged",
        "from": [round(sx), round(sy)],
        "to": [round(tx), round(ty)],
        "coordinate_space": start_cal["coordinate_space"],
        "backing_scale": start_cal["backing_scale"],
    }


def _resolve_modifier_flags(modifiers: list[str] | None) -> int:
    import Quartz

    mapping = {
        "command": Quartz.kCGEventFlagMaskCommand,
        "cmd": Quartz.kCGEventFlagMaskCommand,
        "shift": Quartz.kCGEventFlagMaskShift,
        "option": Quartz.kCGEventFlagMaskAlternate,
        "alt": Quartz.kCGEventFlagMaskAlternate,
        "control": Quartz.kCGEventFlagMaskControl,
        "ctrl": Quartz.kCGEventFlagMaskControl,
    }
    flags = 0
    for mod in modifiers or []:
        flags |= mapping.get(mod.strip().lower(), 0)
    return flags


def press_key(
    key: str,
    modifiers: list[str] | None = None,
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Send a synthetic macOS keystroke via Quartz CGEvent."""
    norm = key.strip().lower()
    if norm not in KEY_CODES:
        return {
            "error": (
                f"Unsupported key '{key}'. Supported examples: "
                "down, up, left, right, space, return, tab, escape, a-z, 0-9."
            )
        }

    import Quartz
    from jarvis.hands_guard import get_shared_hands_guard

    guard = get_shared_hands_guard()
    human_active = guard.check_human_active(abort_event=abort_event)
    if human_active is not None:
        return human_active

    keycode = KEY_CODES[norm]
    flags = _resolve_modifier_flags(modifiers)
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    down_ev = Quartz.CGEventCreateKeyboardEvent(src, keycode, True)
    up_ev = Quartz.CGEventCreateKeyboardEvent(src, keycode, False)
    Quartz.CGEventSetIntegerValueField(down_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
    Quartz.CGEventSetIntegerValueField(up_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
    if flags:
        Quartz.CGEventSetFlags(down_ev, flags)
        Quartz.CGEventSetFlags(up_ev, flags)
    guard.mark_own_event("key", 1)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down_ev)
    time.sleep(0.03)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)
    return {"status": "pressed", "key": norm, "modifiers": modifiers or []}


_SHIFT_CHAR_MAP: dict[str, tuple[str, bool]] = {
    " ": ("space", False),
    "\n": ("return", False),
    "\t": ("tab", False),
    "-": ("-", False),
    "_": ("-", True),
    "=": ("=", False),
    "+": ("=", True),
    ".": (".", False),
    ">": (".", True),
    ",": (",", False),
    "<": (",", True),
    "/": ("/", False),
    "?": ("/", True),
    ";": (";", False),
    ":": (";", True),
    "'": ("'", False),
    '"': ("'", True),
    "[": ("[", False),
    "{": ("[", True),
    "]": ("]", False),
    "}": ("]", True),
    "\\": ("\\", False),
    "|": ("\\", True),
    "`": ("`", False),
    "~": ("`", True),
    "!": ("1", True),
    "@": ("2", True),
    "#": ("3", True),
    "$": ("4", True),
    "%": ("5", True),
    "^": ("6", True),
    "&": ("7", True),
    "*": ("8", True),
    "(": ("9", True),
    ")": ("0", True),
}


def _paste_text_via_clipboard(text: str) -> bool:
    """Paste text reliably into macOS & Electron apps via NSPasteboard + Cmd+V, restoring clipboard."""
    try:
        import AppKit
        import Quartz
        from jarvis.hands_guard import get_shared_hands_guard

        pb = AppKit.NSPasteboard.generalPasteboard()
        prev_text = pb.stringForType_(AppKit.NSPasteboardTypeString)
        pb.clearContents()
        if not pb.setString_forType_(text, AppKit.NSPasteboardTypeString):
            return False

        src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
        v_code = KEY_CODES["v"]
        down_ev = Quartz.CGEventCreateKeyboardEvent(src, v_code, True)
        up_ev = Quartz.CGEventCreateKeyboardEvent(src, v_code, False)
        Quartz.CGEventSetFlags(down_ev, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventSetFlags(up_ev, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventSetIntegerValueField(down_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        Quartz.CGEventSetIntegerValueField(up_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        get_shared_hands_guard().mark_own_event("key", 1)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down_ev)
        time.sleep(0.025)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)
        time.sleep(0.08)

        pb.clearContents()
        if prev_text is not None:
            pb.setString_forType_(prev_text, AppKit.NSPasteboardTypeString)
        return True
    except Exception:
        return False


def type_text(
    text: str,
    press_return: bool = False,
    method: str = "auto",
    abort_event: threading.Event | None = None,
    guard_focus: bool = True,
) -> dict[str, Any]:
    """Type text reliably into macOS/Electron inputs, yielding immediately on human input or focus shift."""
    if not text:
        return {"error": "text cannot be empty"}

    import Quartz
    from jarvis.hands_guard import (
        FOCUS_CHECK_INTERVAL_SECONDS,
        focus_changed,
        get_shared_hands_guard,
        read_focus_snapshot,
    )

    guard = get_shared_hands_guard()
    human_active = guard.check_human_active(abort_event=abort_event)
    if human_active is not None:
        return {**human_active, "chars_landed": 0, "total_chars": len(text)}

    initial_focus = read_focus_snapshot() if guard_focus else None
    used_method = "keystrokes"
    if method != "keystrokes" and _paste_text_via_clipboard(text):
        used_method = "clipboard_paste"
    else:
        src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
        last_focus_check = time.monotonic()
        landed = 0
        for ch in text:
            human_active = guard.check_human_active(abort_event=abort_event)
            if human_active is not None:
                return {**human_active, "chars_landed": landed, "total_chars": len(text)}
            now = time.monotonic()
            if (
                guard_focus
                and initial_focus is not None
                and (now - last_focus_check) >= FOCUS_CHECK_INTERVAL_SECONDS
            ):
                last_focus_check = now
                cur_focus = read_focus_snapshot()
                if focus_changed(initial_focus, cur_focus):
                    if abort_event is not None:
                        abort_event.set()
                    return {
                        "aborted": True,
                        "reason": "focus_moved",
                        "chars_landed": landed,
                        "total_chars": len(text),
                        "new_app": cur_focus.app_name,
                    }

            lower = ch.lower()
            if ch.isalpha() and lower in KEY_CODES:
                code = KEY_CODES[lower]
                need_shift = ch.isupper()
                down_ev = Quartz.CGEventCreateKeyboardEvent(src, code, True)
                up_ev = Quartz.CGEventCreateKeyboardEvent(src, code, False)
                if need_shift:
                    Quartz.CGEventSetFlags(down_ev, Quartz.kCGEventFlagMaskShift)
                    Quartz.CGEventSetFlags(up_ev, Quartz.kCGEventFlagMaskShift)
            elif ch in KEY_CODES:
                code = KEY_CODES[ch]
                down_ev = Quartz.CGEventCreateKeyboardEvent(src, code, True)
                up_ev = Quartz.CGEventCreateKeyboardEvent(src, code, False)
            elif ch in _SHIFT_CHAR_MAP:
                key_name, need_shift = _SHIFT_CHAR_MAP[ch]
                code = KEY_CODES[key_name]
                down_ev = Quartz.CGEventCreateKeyboardEvent(src, code, True)
                up_ev = Quartz.CGEventCreateKeyboardEvent(src, code, False)
                if need_shift:
                    Quartz.CGEventSetFlags(down_ev, Quartz.kCGEventFlagMaskShift)
                    Quartz.CGEventSetFlags(up_ev, Quartz.kCGEventFlagMaskShift)
            else:
                utf16_len = len(ch.encode("utf-16-le")) // 2
                down_ev = Quartz.CGEventCreateKeyboardEvent(src, 0, True)
                up_ev = Quartz.CGEventCreateKeyboardEvent(src, 0, False)
                Quartz.CGEventKeyboardSetUnicodeString(down_ev, utf16_len, ch)
                Quartz.CGEventKeyboardSetUnicodeString(up_ev, utf16_len, ch)

            Quartz.CGEventSetIntegerValueField(down_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
            Quartz.CGEventSetIntegerValueField(up_ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
            guard.mark_own_event("key", 1)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down_ev)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)
            landed += 1
            time.sleep(0.01)

    if press_return:
        time.sleep(0.05)
        ret = press_key("return", abort_event=abort_event)
        if ret.get("aborted"):
            return {**ret, "chars_landed": len(text), "total_chars": len(text)}
    return {
        "status": "typed",
        "length": len(text),
        "chars_landed": len(text),
        "pressed_return": press_return,
        "method": used_method,
    }


def scroll_screen(
    direction: str = "down",
    amount: int = 8,
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Send a scroll wheel event via Quartz CGEvent."""
    import Quartz
    from jarvis.hands_guard import get_shared_hands_guard

    guard = get_shared_hands_guard()
    human_active = guard.check_human_active(abort_event=abort_event)
    if human_active is not None:
        return human_active

    dir_norm = direction.strip().lower()
    amt = max(1, min(50, int(amount)))
    dy = 0
    dx = 0
    if dir_norm == "down":
        dy = -amt
    elif dir_norm == "up":
        dy = amt
    elif dir_norm == "right":
        dx = -amt
    elif dir_norm == "left":
        dx = amt
    else:
        return {"error": "direction must be 'down', 'up', 'left', or 'right'"}

    ev = Quartz.CGEventCreateScrollWheelEvent(
        None,
        Quartz.kCGScrollEventUnitLine,
        2,
        dy,
        dx,
    )
    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
    guard.mark_own_event("scroll", 1)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    return {"status": "scrolled", "direction": dir_norm, "amount": amt}


def get_active_context_hints(max_labels: int = 24) -> dict[str, Any]:
    """Collect active app name, window title, and visible AX button labels for Whisper hints."""
    app_name = ""
    win_title = ""
    labels: list[str] = []
    try:
        import AppKit

        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is not None:
            app_name = str(front.localizedName() or "")
    except Exception:
        pass

    if is_accessibility_trusted(prompt=False):
        try:
            funcs = _load_ax_functions()
            _, app_el, resolved = _resolve_target_application(funcs, app_name="")
            if resolved and not app_name:
                app_name = resolved
            if app_el is not None:
                win_title, items = _collect_ax_nodes(
                    funcs,
                    app_el,
                    max_elements=max(max_labels, 36),
                    max_visited=320,
                    include_menubar=False,
                )
                seen: set[str] = set()
                for item in items:
                    lbl = " ".join(str(item.get("label", "")).split()).strip()
                    if not lbl or len(lbl) > 42:
                        continue
                    key = lbl.lower()
                    if key not in seen:
                        seen.add(key)
                        labels.append(lbl)
                    if len(labels) >= max_labels:
                        break
        except Exception:
            pass

    parts: list[str] = []
    if app_name:
        parts.append(f"App: {app_name}")
    if win_title:
        parts.append(f"Window: {win_title[:60]}")
    if labels:
        parts.append("UI: " + ", ".join(labels[:max_labels]))
    return {
        "app": app_name,
        "window": win_title,
        "labels": labels,
        "hint_text": "; ".join(parts)[:240],
    }


def find_ax_element_in_rect(
    x: float,
    y: float,
    w: float,
    h: float,
) -> dict[str, Any] | None:
    """Snap a user-drawn selection rectangle to the best-matching Accessibility control underneath."""
    if w <= 2 or h <= 2 or not is_accessibility_trusted(prompt=False):
        return None
    try:
        funcs = _load_ax_functions()
        _, app_el, resolved_app = _resolve_target_application(funcs, app_name="")
        if app_el is None:
            return None
        _, items = _collect_ax_nodes(
            funcs,
            app_el,
            max_elements=180,
            max_visited=1600,
            include_menubar=True,
        )
        rx2, ry2 = x + w, y + h
        sel_area = w * h
        best_item: dict[str, Any] | None = None
        best_score = 0.0
        for item in items:
            ix, iy = float(item["x"]), float(item["y"])
            iw, ih = float(item["w"]), float(item["h"])
            if iw <= 4 or ih <= 4:
                continue
            # Ignore huge full-window/scroll containers that swallow everything.
            if iw * ih > max(sel_area * 6.0, 650000.0):
                continue
            ox = max(0.0, min(rx2, ix + iw) - max(x, ix))
            oy = max(0.0, min(ry2, iy + ih) - max(y, iy))
            inter = ox * oy
            if inter <= 0.0:
                continue
            union = sel_area + (iw * ih) - inter
            iou = inter / max(1.0, union)
            coverage = inter / max(1.0, min(sel_area, iw * ih))
            score = iou * 0.65 + coverage * 0.35
            if score > best_score:
                best_score = score
                best_item = {
                    **item,
                    "app": resolved_app,
                    "snap_score": round(score, 3),
                }
        if best_item is not None and best_score >= 0.25:
            best_item.pop("node", None)
            best_item.pop("actions", None)
            return best_item
    except Exception:
        return None
    return None


def crop_screen_region(
    x: float,
    y: float,
    w: float,
    h: float,
    output_path: Path,
) -> dict[str, Any]:
    """Capture and crop a logical-point screen region to a PNG/JPEG file for Circle-to-Ask."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    snap = find_ax_element_in_rect(x, y, w, h)
    tx, ty, tw, th = x, y, w, h
    if snap is not None:
        tx = max(0.0, float(snap["x"]) - 6.0)
        ty = max(0.0, float(snap["y"]) - 6.0)
        tw = float(snap["w"]) + 12.0
        th = float(snap["h"]) + 12.0

    # Try full clean snapshot via ScreenCaptureKit / screencapture, then crop cleanly in AppKit.
    temp_full = output_path.parent / f".circle_raw_{output_path.stem}.jpg"
    cap = capture_screen(temp_full, draw_grid=False, prefer_stream=True)
    try:
        import AppKit

        src_path = Path(str(cap.get("path") or temp_full))
        if src_path.exists():
            img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(src_path))
            if img is not None:
                logical_w = float(cap.get("width") or img.size().width or 1440.0)
                logical_h = float(cap.get("height") or img.size().height or 900.0)
                cx = max(0.0, min(logical_w - 8.0, tx))
                cy = max(0.0, min(logical_h - 8.0, ty))
                cw = max(16.0, min(logical_w - cx, tw))
                ch = max(16.0, min(logical_h - cy, th))
                out_size = AppKit.NSMakeSize(cw, ch)
                target = AppKit.NSImage.alloc().initWithSize_(out_size)
                target.lockFocus()
                # AppKit NSImage drawInRect uses bottom-left source Y coordinates.
                src_y = max(0.0, logical_h - (cy + ch))
                img.drawInRect_fromRect_operation_fraction_(
                    AppKit.NSMakeRect(0.0, 0.0, cw, ch),
                    AppKit.NSMakeRect(cx, src_y, cw, ch),
                    AppKit.NSCompositingOperationCopy,
                    1.0,
                )
                target.unlockFocus()
                tiff = target.TIFFRepresentation()
                rep = AppKit.NSBitmapImageRep.imageRepWithData_(tiff)
                fmt = (
                    AppKit.NSBitmapImageFileTypePNG
                    if output_path.suffix.lower() == ".png"
                    else AppKit.NSBitmapImageFileTypeJPEG
                )
                data = rep.representationUsingType_properties_(fmt, None)
                if data is not None:
                    data.writeToFile_atomically_(str(output_path), True)
                    return {
                        "path": str(output_path),
                        "x": round(cx),
                        "y": round(cy),
                        "w": round(cw),
                        "h": round(ch),
                        "snapped_element": snap,
                    }
    except Exception:
        pass
    finally:
        temp_full.unlink(missing_ok=True)

    # Fallback via screencapture -R
    rx, ry, rw, rh = max(0, int(round(tx))), max(0, int(round(ty))), max(16, int(round(tw))), max(16, int(round(th)))
    subprocess.run(
        ["/usr/sbin/screencapture", "-x", "-R", f"{rx},{ry},{rw},{rh}", str(output_path)],
        capture_output=True,
        timeout=5,
    )
    return {
        "path": str(output_path),
        "x": rx,
        "y": ry,
        "w": rw,
        "h": rh,
        "snapped_element": snap,
    }


def compute_window_rect(
    position: str,
    vis_x: float,
    vis_y: float,
    vis_w: float,
    vis_h: float,
) -> tuple[float, float, float, float] | None:
    """Compute target (x, y, w, h) logical rect inside a visible screen area."""
    norm = (position or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "left": "left_half",
        "right": "right_half",
        "top": "top_half",
        "bottom": "bottom_half",
        "full": "maximize",
        "fullscreen": "maximize",
        "full_screen": "maximize",
        "centre": "center",
    }
    norm = aliases.get(norm, norm)
    hw, hh = vis_w / 2.0, vis_h / 2.0
    rects = {
        "left_half": (vis_x, vis_y, hw, vis_h),
        "right_half": (vis_x + hw, vis_y, hw, vis_h),
        "top_half": (vis_x, vis_y, vis_w, hh),
        "bottom_half": (vis_x, vis_y + hh, vis_w, hh),
        "top_left": (vis_x, vis_y, hw, hh),
        "top_right": (vis_x + hw, vis_y, hw, hh),
        "bottom_left": (vis_x, vis_y + hh, hw, hh),
        "bottom_right": (vis_x + hw, vis_y + hh, hw, hh),
        "maximize": (vis_x, vis_y, vis_w, vis_h),
        "center": (vis_x + vis_w * 0.125, vis_y + vis_h * 0.1, vis_w * 0.75, vis_h * 0.8),
    }
    return rects.get(norm)


def arrange_window(
    position: str = "left_half",
    app_name: str = "",
) -> dict[str, Any]:
    """Tile/position an application window via Accessibility and verify resulting bounds."""
    if not is_accessibility_trusted(prompt=False):
        return {
            "error": "Accessibility permission is required to arrange windows.",
            "needs_accessibility": True,
        }

    try:
        import AppKit
        import Quartz

        screens = AppKit.NSScreen.screens()
        screen = screens[0] if screens else AppKit.NSScreen.mainScreen()
        if screen is None:
            return {"error": "No display available."}
        full_h = float(screen.frame().size.height)
        vf = screen.visibleFrame()
        vis_x = float(vf.origin.x)
        vis_y = full_h - (float(vf.origin.y) + float(vf.size.height))
        vis_w = float(vf.size.width)
        vis_h = float(vf.size.height)

        target = compute_window_rect(position, vis_x, vis_y, vis_w, vis_h)
        if target is None:
            return {
                "error": (
                    f"Unsupported position '{position}'. Use left_half, right_half, "
                    "top_half, bottom_half, maximize, center, top_left, top_right, bottom_left, or bottom_right."
                )
            }
        tx, ty, tw, th = target

        if app_name.strip():
            # Bring requested app to front first so AX exposes its active window reliably.
            subprocess.run(
                ["/usr/bin/open", "-a", app_name.strip()],
                capture_output=True,
                timeout=4,
            )
            time.sleep(0.18)

        funcs = _load_ax_functions()
        _, app_el, resolved_app = _resolve_target_application(funcs, app_name=app_name)
        if app_el is None:
            return {"error": f"No matching running application found for '{app_name or 'frontmost'}'."}

        copy_attr = funcs["AXUIElementCopyAttributeValue"]
        set_attr = funcs.get("AXUIElementSetAttributeValue")
        if set_attr is None:
            return {"error": "AXUIElementSetAttributeValue is unavailable."}

        win_el = None
        for attr in ("AXFocusedWindow", "AXMainWindow"):
            err, candidate = copy_attr(app_el, attr, None)
            if err == 0 and candidate is not None:
                win_el = candidate
                break
        if win_el is None:
            err, wins = copy_attr(app_el, "AXWindows", None)
            if err == 0 and wins and len(wins) > 0:
                win_el = wins[0]
        if win_el is None:
            return {"error": f"No movable window found for {resolved_app}."}

        pos_val = Quartz.AXValueCreate(Quartz.kAXValueCGPointType, Quartz.CGPoint(tx, ty))
        sz_val = Quartz.AXValueCreate(Quartz.kAXValueCGSizeType, Quartz.CGSize(tw, th))
        set_attr(win_el, "AXPosition", pos_val)
        set_attr(win_el, "AXSize", sz_val)
        set_attr(win_el, "AXPosition", pos_val)
        time.sleep(0.08)

        actual = _read_ax_rect(copy_attr, win_el)
        verified = False
        actual_rect = None
        if actual is not None:
            ax, ay, aw, ah = actual
            actual_rect = [round(ax), round(ay), round(aw), round(ah)]
            verified = (
                abs(ax - tx) <= 28.0
                and abs(ay - ty) <= 28.0
                and abs(aw - tw) <= 40.0
                and abs(ah - th) <= 40.0
            )
        norm_pos = (position or "").strip().lower().replace("-", "_").replace(" ", "_")
        return {
            "status": "arranged",
            "app": resolved_app,
            "position": norm_pos,
            "target_rect": [round(tx), round(ty), round(tw), round(th)],
            "actual_rect": actual_rect,
            "verified": verified,
        }
    except Exception as exc:
        return {"error": f"Window arrangement failed: {exc}"}
