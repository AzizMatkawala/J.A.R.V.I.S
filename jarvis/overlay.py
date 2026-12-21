"""Transparent macOS Skydive overlay: pointer, arrows, circles, notes, sketches, and clickable Stop HUD."""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)


@dataclass
class OverlayState:
    pointer_visible: bool = False
    pointer_x: float = 0.0
    pointer_y: float = 0.0
    pointer_pulse: float = 0.0
    pointer_label: str = ""
    box_visible: bool = False
    box_x: float = 0.0
    box_y: float = 0.0
    box_w: float = 0.0
    box_h: float = 0.0
    box_label: str = ""
    circle_visible: bool = False
    circle_x: float = 0.0
    circle_y: float = 0.0
    circle_r: float = 36.0
    circle_label: str = ""
    arrow_visible: bool = False
    arrow_x1: float = 0.0
    arrow_y1: float = 0.0
    arrow_x2: float = 0.0
    arrow_y2: float = 0.0
    arrow_label: str = ""
    note_visible: bool = False
    note_x: float = 0.0
    note_y: float = 0.0
    note_text: str = ""
    sketch_points: list[tuple[float, float]] = field(default_factory=list)
    sketch_label: str = ""
    number_badges: list[dict[str, Any]] = field(default_factory=list)
    hud_text: str = ""
    orb_visible: bool = True
    orb_mode: str = "always"
    orb_state: str = "idle"
    orb_audio_level: float = 0.0
    orb_phase: float = 0.0


class SkydiveOverlay:
    """Manages a click-through full-screen drawing canvas + clickable Stop HUD pill."""

    def __init__(
        self,
        on_stop: Callable[[], None] | None = None,
        on_orb_click: Callable[[], None] | None = None,
        on_orb_move: Callable[[float, float], None] | None = None,
    ) -> None:
        self._state = OverlayState()
        self._lock = threading.Lock()
        self._on_stop = on_stop
        self._on_orb_click = on_orb_click
        self._on_orb_move = on_orb_move
        self._window: Any = None
        self._view: Any = None
        self._hud_window: Any = None
        self._hud_label: Any = None
        self._hud_stop_btn: Any = None
        self._hud_target: Any = None
        self._orb_window: Any = None
        self._orb_view: Any = None
        self._orb_timer: Any = None
        self._orb_ticker: Any = None
        self._orb_size: float = 104.0
        self._selection_window: Any = None
        self._clear_timer: threading.Timer | None = None
        self._screen_w: float = 1440.0
        self._screen_h: float = 900.0

    def set_on_stop(self, callback: Callable[[], None]) -> None:
        self._on_stop = callback

    def set_on_orb_click(self, callback: Callable[[], None]) -> None:
        self._on_orb_click = callback

    def set_on_orb_move(self, callback: Callable[[float, float], None]) -> None:
        self._on_orb_move = callback

    def _default_orb_origin(self) -> tuple[float, float]:
        return (max(20.0, self._screen_w - self._orb_size - 22.0), 84.0)

    def _orb_should_show(self, mode: str, state: str) -> bool:
        if mode == "hidden":
            return False
        if mode == "active":
            return state != "idle"
        return True

    def init_on_main_thread(
        self,
        show_orb: bool = True,
        orb_mode: str | None = None,
        orb_pos: list[float] | tuple[float, float] | None = None,
    ) -> None:
        """Create the click-through canvas window, Stop HUD pill, and floating Neural-Orb HUD."""
        resolved_mode = (orb_mode or ("always" if show_orb else "hidden")).strip().lower()
        if resolved_mode not in ("always", "active", "hidden"):
            resolved_mode = "always" if show_orb else "hidden"
        with self._lock:
            self._state.orb_mode = resolved_mode
            self._state.orb_visible = self._orb_should_show(resolved_mode, self._state.orb_state)
        import Cocoa
        import objc

        screens = Cocoa.NSScreen.screens()
        screen = screens[0] if screens else Cocoa.NSScreen.mainScreen()
        if screen is None:
            return
        frame = screen.frame()
        self._screen_w = float(frame.size.width)
        self._screen_h = float(frame.size.height)

        overlay_ref = self

        class OverlayCanvasView(Cocoa.NSView):
            def isFlipped(self):
                return True

            def drawRect_(self, _rect):
                with overlay_ref._lock:
                    st = OverlayState(
                        **{
                            k: (list(v) if isinstance(v, list) else v)
                            for k, v in overlay_ref._state.__dict__.items()
                        }
                    )

                has_any = (
                    st.pointer_visible
                    or st.box_visible
                    or st.circle_visible
                    or st.arrow_visible
                    or st.note_visible
                    or len(st.sketch_points) >= 2
                    or len(st.number_badges) > 0
                )
                if not has_any:
                    return

                cyan = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.88, 1.0, 0.96)
                cyan_glow = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.88, 1.0, 0.24)
                amber = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.72, 0.12, 0.95)
                dark_bg = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.05, 0.08, 0.12, 0.88)

                # Bounding box
                if st.box_visible and st.box_w > 2 and st.box_h > 2:
                    box_rect = Cocoa.NSMakeRect(st.box_x, st.box_y, st.box_w, st.box_h)
                    box_path = Cocoa.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(box_rect, 8.0, 8.0)
                    cyan_glow.setFill()
                    box_path.fill()
                    cyan.setStroke()
                    box_path.setLineWidth_(2.5)
                    box_path.stroke()
                    if st.box_label:
                        _draw_pill(st.box_label, st.box_x, max(8.0, st.box_y - 30.0), dark_bg, cyan)

                # Circle annotation
                if st.circle_visible and st.circle_r > 2:
                    r = st.circle_r
                    c_rect = Cocoa.NSMakeRect(st.circle_x - r, st.circle_y - r, r * 2, r * 2)
                    c_path = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(c_rect)
                    cyan_glow.setFill()
                    c_path.fill()
                    cyan.setStroke()
                    c_path.setLineWidth_(3.0)
                    c_path.stroke()
                    if st.circle_label:
                        _draw_pill(
                            st.circle_label,
                            max(8.0, st.circle_x - 60.0),
                            max(8.0, st.circle_y - r - 32.0),
                            dark_bg,
                            cyan,
                        )

                # Arrow annotation
                if st.arrow_visible:
                    _draw_arrow(st.arrow_x1, st.arrow_y1, st.arrow_x2, st.arrow_y2, cyan)
                    if st.arrow_label:
                        mx = (st.arrow_x1 + st.arrow_x2) / 2.0
                        my = (st.arrow_y1 + st.arrow_y2) / 2.0 - 26.0
                        _draw_pill(st.arrow_label, max(8.0, mx - 60.0), max(8.0, my), dark_bg, cyan)

                # Multi-point sketch
                if len(st.sketch_points) >= 2:
                    sketch = Cocoa.NSBezierPath.bezierPath()
                    sketch.moveToPoint_(Cocoa.NSMakePoint(*st.sketch_points[0]))
                    for pt in st.sketch_points[1:]:
                        sketch.lineToPoint_(Cocoa.NSMakePoint(*pt))
                    amber.setStroke()
                    sketch.setLineWidth_(3.2)
                    sketch.setLineCapStyle_(Cocoa.NSLineCapStyleRound)
                    sketch.setLineJoinStyle_(Cocoa.NSLineJoinStyleRound)
                    sketch.stroke()
                    if st.sketch_label:
                        sx, sy = st.sketch_points[0]
                        _draw_pill(st.sketch_label, sx, max(8.0, sy - 30.0), dark_bg, amber)

                # Floating text note
                if st.note_visible and st.note_text:
                    _draw_pill(st.note_text, st.note_x, st.note_y, dark_bg, cyan)

                # Set-of-Mark numbered control badges (Opensky / Dive Makeup style)
                for badge in st.number_badges:
                    bx = float(badge.get("x", 0.0))
                    by = float(badge.get("y", 0.0))
                    num = str(badge.get("number", ""))
                    if num:
                        _draw_pill(num, max(4.0, bx - 12.0), max(4.0, by - 12.0), dark_bg, amber)

                # Glowing JARVIS reticle pointer
                if st.pointer_visible:
                    px, py = st.pointer_x, st.pointer_y
                    outer_r = 16.0 + st.pointer_pulse * 14.0
                    outer = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
                        Cocoa.NSMakeRect(px - outer_r, py - outer_r, outer_r * 2, outer_r * 2)
                    )
                    cyan_glow.setFill()
                    outer.fill()
                    cyan.setStroke()
                    outer.setLineWidth_(2.2)
                    outer.stroke()

                    core_r = 5.0
                    core = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
                        Cocoa.NSMakeRect(px - core_r, py - core_r, core_r * 2, core_r * 2)
                    )
                    cyan.setFill()
                    core.fill()

                    if st.pointer_label:
                        _draw_pill(
                            st.pointer_label,
                            min(overlay_ref._screen_w - 240.0, px + 22.0),
                            max(8.0, py - 14.0),
                            dark_bg,
                            cyan,
                        )

        window = Cocoa.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame,
            Cocoa.NSWindowStyleMaskBorderless,
            Cocoa.NSBackingStoreBuffered,
            False,
        )
        window.setOpaque_(False)
        window.setBackgroundColor_(Cocoa.NSColor.clearColor())
        window.setIgnoresMouseEvents_(True)
        window.setHasShadow_(False)
        try:
            window.setSharingType_(Cocoa.NSWindowSharingNone)
        except Exception:
            pass
        window.setLevel_(Cocoa.NSScreenSaverWindowLevel)
        window.setCollectionBehavior_(
            Cocoa.NSWindowCollectionBehaviorCanJoinAllSpaces
            | Cocoa.NSWindowCollectionBehaviorFullScreenAuxiliary
            | Cocoa.NSWindowCollectionBehaviorStationary
        )
        view = OverlayCanvasView.alloc().initWithFrame_(frame)
        window.setContentView_(view)
        window.orderFrontRegardless()
        self._window = window
        self._view = view

        # Separate compact clickable Stop HUD pill at top-center
        class HudStopTarget(Cocoa.NSObject):
            def onStopClicked_(self, _sender):
                if overlay_ref._on_stop is not None:
                    overlay_ref._on_stop()

        hud_w, hud_h = 460.0, 38.0
        hud_x = (self._screen_w - hud_w) / 2.0
        hud_y = self._screen_h - 74.0  # AppKit bottom-left origin for NSWindow frame!
        hud_frame = Cocoa.NSMakeRect(hud_x, hud_y, hud_w, hud_h)
        hud_win = Cocoa.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            hud_frame,
            Cocoa.NSWindowStyleMaskBorderless,
            Cocoa.NSBackingStoreBuffered,
            False,
        )
        hud_win.setOpaque_(False)
        hud_win.setBackgroundColor_(Cocoa.NSColor.clearColor())
        hud_win.setHasShadow_(True)
        try:
            hud_win.setSharingType_(Cocoa.NSWindowSharingNone)
        except Exception:
            pass
        hud_win.setLevel_(Cocoa.NSScreenSaverWindowLevel + 1)
        hud_win.setCollectionBehavior_(
            Cocoa.NSWindowCollectionBehaviorCanJoinAllSpaces
            | Cocoa.NSWindowCollectionBehaviorFullScreenAuxiliary
        )

        hud_bg = Cocoa.NSVisualEffectView.alloc().initWithFrame_(Cocoa.NSMakeRect(0, 0, hud_w, hud_h))
        hud_bg.setMaterial_(Cocoa.NSVisualEffectMaterialHUDWindow)
        hud_bg.setState_(Cocoa.NSVisualEffectStateActive)
        hud_bg.setWantsLayer_(True)
        hud_bg.layer().setCornerRadius_(12.0)
        hud_bg.layer().setBorderWidth_(1.5)
        hud_bg.layer().setBorderColor_(
            Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.88, 1.0, 0.85).CGColor()
        )

        lbl = Cocoa.NSTextField.labelWithString_("◈ J.A.R.V.I.S.")
        lbl.setFrame_(Cocoa.NSMakeRect(14, 8, 355, 22))
        lbl.setFont_(Cocoa.NSFont.boldSystemFontOfSize_(12.5))
        lbl.setTextColor_(Cocoa.NSColor.whiteColor())
        hud_bg.addSubview_(lbl)

        stop_target = HudStopTarget.alloc().init()
        btn = Cocoa.NSButton.buttonWithTitle_target_action_("■ Stop", stop_target, "onStopClicked:")
        btn.setFrame_(Cocoa.NSMakeRect(hud_w - 82, 5, 70, 28))
        btn.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        hud_bg.addSubview_(btn)

        hud_win.setContentView_(hud_bg)
        hud_win.orderOut_(None)

        self._hud_window = hud_win
        self._hud_label = lbl
        self._hud_stop_btn = btn
        self._hud_target = stop_target

        # Floating animated, draggable & clickable Neural-Orb HUD
        orb_size = self._orb_size
        default_x, default_y = self._default_orb_origin()
        if orb_pos and len(orb_pos) == 2:
            orb_x = max(8.0, min(self._screen_w - orb_size - 8.0, float(orb_pos[0])))
            orb_y = max(8.0, min(self._screen_h - orb_size - 8.0, float(orb_pos[1])))
        else:
            orb_x, orb_y = default_x, default_y
        orb_rect = Cocoa.NSMakeRect(orb_x, orb_y, orb_size, orb_size)
        orb_win = Cocoa.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            orb_rect,
            Cocoa.NSWindowStyleMaskBorderless,
            Cocoa.NSBackingStoreBuffered,
            False,
        )
        orb_win.setOpaque_(False)
        orb_win.setBackgroundColor_(Cocoa.NSColor.clearColor())
        orb_win.setIgnoresMouseEvents_(False)
        orb_win.setHasShadow_(False)
        try:
            orb_win.setSharingType_(Cocoa.NSWindowSharingNone)
        except Exception:
            pass
        orb_win.setLevel_(Cocoa.NSScreenSaverWindowLevel + 1)
        orb_win.setCollectionBehavior_(
            Cocoa.NSWindowCollectionBehaviorCanJoinAllSpaces
            | Cocoa.NSWindowCollectionBehaviorFullScreenAuxiliary
            | Cocoa.NSWindowCollectionBehaviorStationary
        )

        class NeuralOrbView(Cocoa.NSView):
            def isFlipped(self):
                return True

            def acceptsFirstMouse_(self, _event):
                return True

            def mouseDown_(self, event):
                loc = Cocoa.NSEvent.mouseLocation()
                origin = orb_win.frame().origin
                self._drag_start_mouse = (float(loc.x), float(loc.y))
                self._drag_start_origin = (float(origin.x), float(origin.y))
                self._did_drag = False

            def mouseDragged_(self, event):
                if not hasattr(self, "_drag_start_mouse"):
                    return
                loc = Cocoa.NSEvent.mouseLocation()
                dx = float(loc.x) - self._drag_start_mouse[0]
                dy = float(loc.y) - self._drag_start_mouse[1]
                if math.hypot(dx, dy) >= 5.0:
                    self._did_drag = True
                nx = max(8.0, min(overlay_ref._screen_w - orb_size - 8.0, self._drag_start_origin[0] + dx))
                ny = max(8.0, min(overlay_ref._screen_h - orb_size - 8.0, self._drag_start_origin[1] + dy))
                orb_win.setFrameOrigin_(Cocoa.NSMakePoint(nx, ny))

            def mouseUp_(self, _event):
                if getattr(self, "_did_drag", False):
                    origin = orb_win.frame().origin
                    if overlay_ref._on_orb_move is not None:
                        overlay_ref._on_orb_move(float(origin.x), float(origin.y))
                elif overlay_ref._on_orb_click is not None:
                    overlay_ref._on_orb_click()

            def drawRect_(self, _rect):
                with overlay_ref._lock:
                    visible = overlay_ref._state.orb_visible
                    state = overlay_ref._state.orb_state
                    level = overlay_ref._state.orb_audio_level
                    phase = overlay_ref._state.orb_phase
                if not visible:
                    return

                cx = orb_size * 0.5
                cy = orb_size * 0.5
                pulse = 0.5 + 0.5 * math.sin(phase)

                if state == "tool":
                    primary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.78, 0.16, 0.95)
                    secondary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.92, 1.0, 0.90)
                    halo_alpha = 0.24 + 0.10 * pulse
                    spin = phase * 2.2
                    core_r = 11.0 + 3.0 * pulse
                elif state == "thinking":
                    primary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.20, 0.88, 1.0, 0.96)
                    secondary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.55, 0.72, 1.0, 0.85)
                    halo_alpha = 0.20 + 0.08 * pulse
                    spin = phase * 1.65
                    core_r = 9.5 + 2.5 * (1.0 - pulse)
                elif state == "listening":
                    primary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.96, 1.0, 0.98)
                    secondary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.35, 1.0, 0.85, 0.90)
                    halo_alpha = 0.22 + 0.30 * min(1.0, level * 1.5)
                    spin = phase * 1.1
                    core_r = 12.0 + 8.5 * min(1.0, level * 1.6)
                elif state == "speaking":
                    primary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.15, 0.86, 1.0, 0.96)
                    secondary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.65, 1.0, 0.88)
                    halo_alpha = 0.22 + 0.18 * pulse
                    spin = phase * 1.25
                    core_r = 12.0 + 5.5 * pulse
                elif state == "rejected":
                    primary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.32, 0.28, 0.95)
                    secondary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.55, 0.20, 0.85)
                    halo_alpha = 0.30
                    spin = phase * 2.5
                    core_r = 13.0
                else:
                    primary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.82, 0.96, 0.78)
                    secondary = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.65, 0.88, 0.45)
                    halo_alpha = 0.10 + 0.06 * pulse
                    spin = phase * 0.45
                    core_r = 10.0 + 2.2 * pulse

                # Subtle obsidian backdrop circle
                bg = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.04, 0.07, 0.11, 0.78)
                bg_r = 42.0
                bg_path = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
                    Cocoa.NSMakeRect(cx - bg_r, cy - bg_r, bg_r * 2, bg_r * 2)
                )
                bg.setFill()
                bg_path.fill()

                halo = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                    primary.redComponent(),
                    primary.greenComponent(),
                    primary.blueComponent(),
                    halo_alpha,
                )
                halo_r = 35.0 + (8.0 * min(1.0, level * 1.5) if state == "listening" else 4.0 * pulse)
                halo_path = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
                    Cocoa.NSMakeRect(cx - halo_r, cy - halo_r, halo_r * 2, halo_r * 2)
                )
                halo.setFill()
                halo_path.fill()

                # Counter-rotating segmented orbital rings
                primary.setStroke()
                for seg in range(3):
                    a0 = spin + seg * (2.0 * math.pi / 3.0)
                    _draw_arc_segment(cx, cy, 33.0, a0, a0 + 1.35, 2.2)

                secondary.setStroke()
                for seg in range(2):
                    a0 = -spin * 1.35 + seg * math.pi
                    _draw_arc_segment(cx, cy, 24.0, a0, a0 + 1.75, 1.8)

                # Orbiting neural nodes around core
                node_r = 2.6
                for idx in range(6):
                    ang = spin * 0.85 + idx * (math.pi / 3.0)
                    r_orb = 18.0 + (4.0 * min(1.0, level * 1.4) if state == "listening" else 1.5 * math.sin(phase + idx))
                    nx = cx + r_orb * math.cos(ang)
                    ny = cy + r_orb * math.sin(ang)
                    dot = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
                        Cocoa.NSMakeRect(nx - node_r, ny - node_r, node_r * 2, node_r * 2)
                    )
                    (primary if idx % 2 == 0 else secondary).setFill()
                    dot.fill()

                # Central glowing core
                core_path = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
                    Cocoa.NSMakeRect(cx - core_r, cy - core_r, core_r * 2, core_r * 2)
                )
                primary.setFill()
                core_path.fill()
                center_dot = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
                    Cocoa.NSMakeRect(cx - 4.0, cy - 4.0, 8.0, 8.0)
                )
                Cocoa.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.90).setFill()
                center_dot.fill()

        class OrbTicker(Cocoa.NSObject):
            def tick_(self, _timer):
                with overlay_ref._lock:
                    if not overlay_ref._state.orb_visible:
                        return
                    st_name = overlay_ref._state.orb_state
                    step = 0.09 if st_name == "idle" else 0.22
                    overlay_ref._state.orb_phase = (overlay_ref._state.orb_phase + step) % (math.pi * 200.0)
                    overlay_ref._state.orb_audio_level *= 0.82
                if overlay_ref._orb_view is not None:
                    overlay_ref._orb_view.setNeedsDisplay_(True)

        orb_view = NeuralOrbView.alloc().initWithFrame_(Cocoa.NSMakeRect(0, 0, orb_size, orb_size))
        orb_win.setContentView_(orb_view)
        if self._orb_should_show(resolved_mode, self._state.orb_state):
            orb_win.orderFrontRegardless()
        else:
            orb_win.orderOut_(None)

        ticker = OrbTicker.alloc().init()
        timer = Cocoa.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.05, ticker, "tick:", None, True
        )
        self._orb_window = orb_win
        self._orb_view = orb_view
        self._orb_ticker = ticker
        self._orb_timer = timer

    def _redraw(self) -> None:
        if self._view is None:
            return
        try:
            from PyObjCTools import AppHelper

            AppHelper.callAfter(self._view.setNeedsDisplay_, True)
        except Exception:
            pass

    def _schedule_auto_clear(self, duration: float) -> None:
        if self._clear_timer is not None:
            self._clear_timer.cancel()
        if duration > 0:
            self._clear_timer = threading.Timer(duration, self.clear_annotations)
            self._clear_timer.daemon = True
            self._clear_timer.start()

    def set_orb_state(self, state: str, audio_level: float | None = None) -> None:
        """Update floating Neural-Orb animation state ('idle', 'listening', 'thinking', 'tool', 'speaking', 'rejected')."""
        norm = (state or "idle").strip().lower()
        with self._lock:
            self._state.orb_state = norm
            if audio_level is not None:
                self._state.orb_audio_level = max(0.0, min(1.0, float(audio_level)))
            should_show = self._orb_should_show(self._state.orb_mode, norm)
            vis_changed = should_show != self._state.orb_visible
            self._state.orb_visible = should_show
        if self._orb_view is None:
            return
        try:
            from PyObjCTools import AppHelper

            def update():
                if vis_changed and self._orb_window is not None:
                    if should_show:
                        self._orb_window.orderFrontRegardless()
                    else:
                        self._orb_window.orderOut_(None)
                if should_show:
                    self._orb_view.setNeedsDisplay_(True)

            AppHelper.callAfter(update)
        except Exception:
            pass

    def set_orb_mode(self, mode: str) -> None:
        """Set Neural-Orb visibility mode: 'always', 'active' (only while talking/working), or 'hidden'."""
        norm = (mode or "always").strip().lower()
        if norm not in ("always", "active", "hidden"):
            norm = "always"
        with self._lock:
            self._state.orb_mode = norm
            should_show = self._orb_should_show(norm, self._state.orb_state)
            self._state.orb_visible = should_show
        if self._orb_window is None:
            return
        try:
            from PyObjCTools import AppHelper

            def update():
                if should_show:
                    self._orb_window.orderFrontRegardless()
                    if self._orb_view is not None:
                        self._orb_view.setNeedsDisplay_(True)
                else:
                    self._orb_window.orderOut_(None)

            AppHelper.callAfter(update)
        except Exception:
            pass

    def reset_orb_position(self) -> tuple[float, float]:
        """Restore the Neural-Orb to its default bottom-right location."""
        dx, dy = self._default_orb_origin()
        if self._orb_window is not None:
            try:
                import Cocoa
                from PyObjCTools import AppHelper

                AppHelper.callAfter(
                    self._orb_window.setFrameOrigin_,
                    Cocoa.NSMakePoint(dx, dy),
                )
            except Exception:
                pass
        return (dx, dy)

    def set_orb_visible(self, visible: bool) -> None:
        """Show or hide the floating Neural-Orb HUD."""
        self.set_orb_mode("always" if visible else "hidden")

    def stop_orb(self) -> None:
        """Stop the Neural-Orb animation timer cleanly."""
        if self._orb_timer is not None:
            try:
                self._orb_timer.invalidate()
            except Exception:
                pass
            self._orb_timer = None
        if self._orb_window is not None:
            try:
                self._orb_window.orderOut_(None)
            except Exception:
                pass

    def set_hud(self, text: str) -> None:
        with self._lock:
            self._state.hud_text = text
        if self._hud_window is None:
            return
        try:
            from PyObjCTools import AppHelper

            def update():
                if text:
                    self._hud_label.setStringValue_(text)
                    self._hud_window.orderFrontRegardless()
                else:
                    self._hud_window.orderOut_(None)

            AppHelper.callAfter(update)
        except Exception:
            pass

    def show_pointer(
        self,
        x: float,
        y: float,
        label: str = "",
        pulse: float = 0.0,
        auto_clear_seconds: float = 0.0,
    ) -> None:
        with self._lock:
            self._state.pointer_visible = True
            self._state.pointer_x = float(x)
            self._state.pointer_y = float(y)
            self._state.pointer_label = label
            self._state.pointer_pulse = pulse
        self._redraw()
        if auto_clear_seconds > 0:
            self._schedule_auto_clear(auto_clear_seconds)

    def pulse_click(self, x: float, y: float) -> None:
        for val in (0.3, 0.8, 1.0, 0.4, 0.0):
            with self._lock:
                self._state.pointer_visible = True
                self._state.pointer_x = float(x)
                self._state.pointer_y = float(y)
                self._state.pointer_pulse = val
            self._redraw()
            time.sleep(0.045)

    def show_box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        label: str = "",
        auto_clear_seconds: float = 6.0,
    ) -> None:
        with self._lock:
            self._state.box_visible = True
            self._state.box_x = float(x)
            self._state.box_y = float(y)
            self._state.box_w = float(w)
            self._state.box_h = float(h)
            self._state.box_label = label
        self._redraw()
        if auto_clear_seconds > 0:
            self._schedule_auto_clear(auto_clear_seconds)

    def show_circle(
        self,
        x: float,
        y: float,
        radius: float = 36.0,
        label: str = "",
        auto_clear_seconds: float = 6.0,
    ) -> None:
        with self._lock:
            self._state.circle_visible = True
            self._state.circle_x = float(x)
            self._state.circle_y = float(y)
            self._state.circle_r = max(8.0, float(radius))
            self._state.circle_label = label
        self._redraw()
        if auto_clear_seconds > 0:
            self._schedule_auto_clear(auto_clear_seconds)

    def show_arrow(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        label: str = "",
        auto_clear_seconds: float = 6.0,
    ) -> None:
        with self._lock:
            self._state.arrow_visible = True
            self._state.arrow_x1 = float(x1)
            self._state.arrow_y1 = float(y1)
            self._state.arrow_x2 = float(x2)
            self._state.arrow_y2 = float(y2)
            self._state.arrow_label = label
        self._redraw()
        if auto_clear_seconds > 0:
            self._schedule_auto_clear(auto_clear_seconds)

    def show_note(
        self,
        x: float,
        y: float,
        text: str,
        auto_clear_seconds: float = 8.0,
    ) -> None:
        with self._lock:
            self._state.note_visible = True
            self._state.note_x = float(x)
            self._state.note_y = float(y)
            self._state.note_text = text
        self._redraw()
        if auto_clear_seconds > 0:
            self._schedule_auto_clear(auto_clear_seconds)

    def show_sketch(
        self,
        points: list[tuple[float, float]],
        label: str = "",
        auto_clear_seconds: float = 8.0,
    ) -> None:
        with self._lock:
            self._state.sketch_points = [(float(px), float(py)) for px, py in points]
            self._state.sketch_label = label
        self._redraw()
        if auto_clear_seconds > 0:
            self._schedule_auto_clear(auto_clear_seconds)

    def hide_pointer(self) -> None:
        """Hide only the cyan cursor pointer while preserving any guidance shapes."""
        with self._lock:
            self._state.pointer_visible = False
            self._state.pointer_label = ""
            self._state.pointer_pulse = 0.0
        self._redraw()

    def show_number_badges(
        self,
        badges: list[dict[str, Any]],
        auto_clear_seconds: float = 25.0,
    ) -> None:
        """Render numbered pill badges over live screen controls for deterministic `click <N>`."""
        with self._lock:
            self._state.number_badges = list(badges)
        self._redraw()
        if auto_clear_seconds > 0:
            self._schedule_auto_clear(auto_clear_seconds)

    def clear_number_badges(self) -> None:
        with self._lock:
            self._state.number_badges = []
        self._redraw()

    def clear_annotations(self) -> None:
        if self._clear_timer is not None:
            self._clear_timer.cancel()
            self._clear_timer = None
        with self._lock:
            self._state.pointer_visible = False
            self._state.pointer_label = ""
            self._state.pointer_pulse = 0.0
            self._state.box_visible = False
            self._state.box_label = ""
            self._state.circle_visible = False
            self._state.circle_label = ""
            self._state.arrow_visible = False
            self._state.arrow_label = ""
            self._state.note_visible = False
            self._state.note_text = ""
            self._state.sketch_points = []
            self._state.sketch_label = ""
            self._state.number_badges = []
        self._redraw()

    def begin_region_selection(
        self,
        output_path: Any,
        on_complete: Callable[[dict[str, Any] | None], None],
    ) -> None:
        """Show an interactive fullscreen lasso overlay so the user can circle anything on screen."""
        from pathlib import Path

        try:
            import Cocoa
            from PyObjCTools import AppHelper
        except Exception:
            on_complete(None)
            return

        if self._selection_window is not None:
            return

        screens = Cocoa.NSScreen.screens()
        screen = screens[0] if screens else Cocoa.NSScreen.mainScreen()
        if screen is None:
            on_complete(None)
            return
        frame = screen.frame()
        overlay_ref = self
        out_path = Path(output_path)

        class SelectionWindow(Cocoa.NSWindow):
            def canBecomeKeyWindow(self):
                return True

        class SelectionView(Cocoa.NSView):
            def isFlipped(self):
                return True

            def acceptsFirstResponder(self):
                return True

            def initWithFrame_(self, rect):
                self = super().initWithFrame_(rect)
                if self is not None:
                    self._points: list[tuple[float, float]] = []
                    self._dragging = False
                return self

            def resetCursorRects(self):
                self.addCursorRect_cursor_(self.bounds(), Cocoa.NSCursor.crosshairCursor())

            def _finish(self, cancelled: bool = False):
                win = overlay_ref._selection_window
                overlay_ref._selection_window = None
                pts = list(self._points)
                if win is not None:
                    win.orderOut_(None)
                if cancelled or len(pts) < 2:
                    on_complete(None)
                    return

                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                rx = max(0.0, min(xs))
                ry = max(0.0, min(ys))
                rw = max(24.0, max(xs) - rx)
                rh = max(24.0, max(ys) - ry)

                def _capture_worker():
                    from jarvis.ui_control import crop_screen_region

                    time.sleep(0.06)  # Allow window server to remove tint before crop.
                    info = crop_screen_region(rx, ry, rw, rh, out_path)
                    snapped = info.get("snapped_element")
                    bx = float(snapped["x"]) if snapped else info["x"]
                    by = float(snapped["y"]) if snapped else info["y"]
                    bw = float(snapped["w"]) if snapped else info["w"]
                    bh = float(snapped["h"]) if snapped else info["h"]
                    lbl = str(snapped.get("label", ""))[:32] if snapped else "Selected Region"
                    overlay_ref.show_box(bx, by, bw, bh, label=lbl, auto_clear_seconds=10.0)
                    on_complete(info)

                threading.Thread(target=_capture_worker, daemon=True).start()

            def mouseDown_(self, event):
                loc = self.convertPoint_fromView_(event.locationInWindow(), None)
                self._points = [(float(loc.x), float(loc.y))]
                self._dragging = True
                self.setNeedsDisplay_(True)

            def mouseDragged_(self, event):
                if not self._dragging:
                    return
                loc = self.convertPoint_fromView_(event.locationInWindow(), None)
                self._points.append((float(loc.x), float(loc.y)))
                self.setNeedsDisplay_(True)

            def mouseUp_(self, event):
                if not self._dragging:
                    return
                self._dragging = False
                loc = self.convertPoint_fromView_(event.locationInWindow(), None)
                self._points.append((float(loc.x), float(loc.y)))
                self._finish(cancelled=False)

            def keyDown_(self, event):
                if int(event.keyCode()) == 53:  # Escape cancels
                    self._finish(cancelled=True)

            def drawRect_(self, _rect):
                Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.02, 0.05, 0.09, 0.24).setFill()
                Cocoa.NSBezierPath.fillRect_(self.bounds())

                cyan = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.90, 1.0, 0.96)
                cyan_glow = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.90, 1.0, 0.16)
                dark_bg = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.04, 0.07, 0.12, 0.90)
                _draw_pill(
                    "Circle or drag around target — release to send to JARVIS (Esc to cancel)",
                    max(20.0, overlay_ref._screen_w * 0.5 - 245.0),
                    42.0,
                    dark_bg,
                    cyan,
                )

                if len(self._points) >= 2:
                    xs = [p[0] for p in self._points]
                    ys = [p[1] for p in self._points]
                    rx, ry = min(xs), min(ys)
                    rw, rh = max(4.0, max(xs) - rx), max(4.0, max(ys) - ry)
                    box_path = Cocoa.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                        Cocoa.NSMakeRect(rx, ry, rw, rh), 8.0, 8.0
                    )
                    cyan_glow.setFill()
                    box_path.fill()
                    cyan.setStroke()
                    box_path.setLineWidth_(2.0)
                    box_path.stroke()

                    lasso = Cocoa.NSBezierPath.bezierPath()
                    lasso.moveToPoint_(Cocoa.NSMakePoint(*self._points[0]))
                    for px, py in self._points[1:]:
                        lasso.lineToPoint_(Cocoa.NSMakePoint(px, py))
                    lasso.setLineWidth_(3.2)
                    lasso.setLineCapStyle_(Cocoa.NSLineCapStyleRound)
                    lasso.stroke()

        def _present():
            sel_win = SelectionWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                frame,
                Cocoa.NSWindowStyleMaskBorderless,
                Cocoa.NSBackingStoreBuffered,
                False,
            )
            sel_win.setOpaque_(False)
            sel_win.setBackgroundColor_(Cocoa.NSColor.clearColor())
            sel_win.setHasShadow_(False)
            sel_win.setLevel_(Cocoa.NSScreenSaverWindowLevel + 2)
            sel_view = SelectionView.alloc().initWithFrame_(frame)
            sel_win.setContentView_(sel_view)
            sel_win.makeFirstResponder_(sel_view)
            Cocoa.NSApp.activateIgnoringOtherApps_(True)
            sel_win.makeKeyAndOrderFront_(None)
            self._selection_window = sel_win

        AppHelper.callAfter(_present)

    def clear_all(self) -> None:
        self.clear_annotations()
        self.set_hud("")


def _draw_arc_segment(
    cx: float,
    cy: float,
    radius: float,
    start_rad: float,
    end_rad: float,
    width: float = 2.0,
    steps: int = 18,
) -> None:
    import Cocoa

    path = Cocoa.NSBezierPath.bezierPath()
    path.setLineWidth_(width)
    path.setLineCapStyle_(Cocoa.NSLineCapStyleRound)
    for idx in range(steps + 1):
        t = idx / max(1, steps)
        ang = start_rad + (end_rad - start_rad) * t
        px = cx + radius * math.cos(ang)
        py = cy + radius * math.sin(ang)
        if idx == 0:
            path.moveToPoint_(Cocoa.NSMakePoint(px, py))
        else:
            path.lineToPoint_(Cocoa.NSMakePoint(px, py))
    path.stroke()


def _draw_arrow(x1: float, y1: float, x2: float, y2: float, color: Any) -> None:
    import Cocoa

    color.setStroke()
    color.setFill()
    shaft = Cocoa.NSBezierPath.bezierPath()
    shaft.moveToPoint_(Cocoa.NSMakePoint(x1, y1))
    shaft.lineToPoint_(Cocoa.NSMakePoint(x2, y2))
    shaft.setLineWidth_(3.2)
    shaft.setLineCapStyle_(Cocoa.NSLineCapStyleRound)
    shaft.stroke()

    angle = math.atan2(y2 - y1, x2 - x1)
    head_len = 14.0
    spread = math.pi / 6.0
    p1 = Cocoa.NSMakePoint(
        x2 - head_len * math.cos(angle - spread),
        y2 - head_len * math.sin(angle - spread),
    )
    p2 = Cocoa.NSMakePoint(
        x2 - head_len * math.cos(angle + spread),
        y2 - head_len * math.sin(angle + spread),
    )
    head = Cocoa.NSBezierPath.bezierPath()
    head.moveToPoint_(Cocoa.NSMakePoint(x2, y2))
    head.lineToPoint_(p1)
    head.lineToPoint_(p2)
    head.closePath()
    head.fill()


def _draw_pill(
    text: str,
    x: float,
    y: float,
    bg_color: Any,
    border_color: Any,
) -> None:
    import Cocoa

    attrs = {
        Cocoa.NSFontAttributeName: Cocoa.NSFont.boldSystemFontOfSize_(12.5),
        Cocoa.NSForegroundColorAttributeName: Cocoa.NSColor.whiteColor(),
    }
    ns_str = Cocoa.NSString.stringWithString_(text)
    size = ns_str.sizeWithAttributes_(attrs)
    pad_x, pad_y = 10.0, 5.0
    rect = Cocoa.NSMakeRect(x, y, size.width + pad_x * 2, size.height + pad_y * 2)
    pill = Cocoa.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 8.0, 8.0)
    bg_color.setFill()
    pill.fill()
    border_color.setStroke()
    pill.setLineWidth_(1.5)
    pill.stroke()
    ns_str.drawAtPoint_withAttributes_(Cocoa.NSMakePoint(x + pad_x, y + pad_y), attrs)
