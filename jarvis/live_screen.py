"""Continuous macOS ScreenCaptureKit video stream and in-memory live frame buffer."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

CV_PIXEL_FORMAT_BGRA = 0x42475241  # 'BGRA'


@dataclass
class LiveScreenFrame:
    """Single 1:1 logical display frame captured from the continuous live stream."""

    seq: int
    timestamp: float
    wall_time: float
    width: int
    height: int
    cursor_x: float
    cursor_y: float
    jpeg_bytes: bytes
    raw_jpeg_bytes: bytes
    source: str = "screencapturekit"


def encode_bgra_to_jpegs(
    raw_bytes: bytes,
    src_width: int,
    src_height: int,
    bytes_per_row: int,
    target_width: int,
    target_height: int,
    cursor_xy: tuple[float, float] | None = None,
    draw_grid: bool = True,
    quality: float = 0.74,
) -> tuple[bytes, bytes]:
    """Encode raw BGRA pixel bytes into (annotated_jpeg, raw_jpeg) at target logical dimensions."""
    import AppKit
    import Quartz

    provider = Quartz.CGDataProviderCreateWithData(None, raw_bytes, len(raw_bytes), None)
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    bitmap_info = Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaPremultipliedFirst
    cg_img = Quartz.CGImageCreate(
        src_width,
        src_height,
        8,
        32,
        bytes_per_row,
        cs,
        bitmap_info,
        provider,
        None,
        False,
        Quartz.kCGRenderingIntentDefault,
    )
    if cg_img is None:
        return b"", b""
    return encode_cgimage_to_jpegs(
        cg_img,
        target_width=target_width,
        target_height=target_height,
        cursor_xy=cursor_xy,
        draw_grid=draw_grid,
        quality=quality,
    )


def encode_cgimage_to_jpegs(
    cg_img: Any,
    target_width: int,
    target_height: int,
    cursor_xy: tuple[float, float] | None = None,
    draw_grid: bool = True,
    quality: float = 0.74,
) -> tuple[bytes, bytes]:
    """Encode a CGImageRef into (annotated_jpeg, raw_jpeg) at exact 1:1 logical points."""
    import AppKit

    from jarvis.ui_control import _draw_grid_and_cursor_on_rep

    ns_img = AppKit.NSImage.alloc().initWithCGImage_size_(cg_img, (target_width, target_height))
    if ns_img is None:
        return b"", b""

    raw_rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(cg_img)
    raw_jpeg = b""
    if raw_rep is not None:
        raw_data = raw_rep.representationUsingType_properties_(
            AppKit.NSBitmapImageFileTypeJPEG,
            {AppKit.NSImageCompressionFactor: quality},
        )
        if raw_data is not None:
            raw_jpeg = bytes(raw_data)

    ann_rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None,
        target_width,
        target_height,
        8,
        4,
        True,
        False,
        AppKit.NSCalibratedRGBColorSpace,
        0,
        0,
    )
    if ann_rep is None:
        return raw_jpeg, raw_jpeg

    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(ann_rep)
    if ctx is None:
        return raw_jpeg, raw_jpeg

    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(ctx)
    ns_img.drawInRect_fromRect_operation_fraction_(
        ((0, 0), (target_width, target_height)),
        AppKit.NSZeroRect,
        AppKit.NSCompositeCopy,
        1.0,
    )
    if draw_grid or cursor_xy is not None:
        _draw_grid_and_cursor_on_rep(
            target_width,
            target_height,
            draw_grid=draw_grid,
            cursor_xy=cursor_xy,
        )
    ctx.flushGraphics()
    AppKit.NSGraphicsContext.restoreGraphicsState()

    ann_data = ann_rep.representationUsingType_properties_(
        AppKit.NSBitmapImageFileTypeJPEG,
        {AppKit.NSImageCompressionFactor: quality},
    )
    ann_jpeg = bytes(ann_data) if ann_data is not None else raw_jpeg
    return ann_jpeg, raw_jpeg


class LiveScreenStream:
    """Maintains an always-fresh rolling buffer of 1:1 logical screen frames + live cursor."""

    def __init__(self, fps: float = 4.0, max_frames: int = 12) -> None:
        self._fps = max(1.0, min(15.0, float(fps)))
        self._max_frames = max(2, int(max_frames))
        self._lock = threading.Lock()
        self._frame_cond = threading.Condition(self._lock)
        self._frames: deque[LiveScreenFrame] = deque(maxlen=self._max_frames)
        self._seq = 0
        self._running = False
        self._backend = "inactive"
        self._stream: Any = None
        self._delegate: Any = None
        self._poll_stop: threading.Event | None = None
        self._poll_thread: threading.Thread | None = None
        self._mirror_path: Path | None = None
        self._last_mirror_ts = 0.0
        self._last_encode_ts = 0.0
        self._on_frame: Callable[[LiveScreenFrame], None] | None = None
        self._last_error = ""

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    def set_frame_callback(self, callback: Callable[[LiveScreenFrame], None] | None) -> None:
        self._on_frame = callback

    def status(self) -> dict[str, Any]:
        with self._lock:
            latest = self._frames[-1] if self._frames else None
            age_ms = round((time.monotonic() - latest.timestamp) * 1000.0, 1) if latest else None
            return {
                "running": self._running,
                "backend": self._backend,
                "fps": self._fps,
                "buffered_frames": len(self._frames),
                "latest_seq": self._seq,
                "latest_age_ms": age_ms,
                "cursor": (
                    [round(latest.cursor_x, 1), round(latest.cursor_y, 1)]
                    if latest is not None
                    else None
                ),
                "resolution": [latest.width, latest.height] if latest is not None else None,
                "last_error": self._last_error or None,
            }

    def start(
        self,
        fps: float | None = None,
        mirror_path: Path | None = None,
        on_frame: Callable[[LiveScreenFrame], None] | None = None,
    ) -> tuple[bool, str]:
        """Start continuous 1:1 logical ScreenCaptureKit capture (or Quartz polling fallback)."""
        from jarvis.ui_control import get_display_info, get_mouse_position, has_screen_capture_permission

        if fps is not None:
            self._fps = max(1.0, min(15.0, float(fps)))
        if mirror_path is not None:
            self._mirror_path = Path(mirror_path).expanduser()
        if on_frame is not None:
            self._on_frame = on_frame

        if self._running:
            return True, f"already_running ({self._backend})"

        if not has_screen_capture_permission():
            self._last_error = "Screen Recording permission required."
            return False, self._last_error

        ok, msg = self._start_screencapturekit(get_display_info, get_mouse_position)
        if ok:
            self._last_error = ""
            return True, msg

        logger.warning("ScreenCaptureKit video stream unavailable (%s); trying Quartz display loop.", msg)
        ok2, msg2 = self._start_cgdisplay_poll(get_display_info, get_mouse_position)
        if ok2:
            self._last_error = ""
            return True, msg2

        self._last_error = f"{msg} | {msg2}"
        return False, self._last_error

    def _start_screencapturekit(
        self,
        get_display_info_fn: Callable[[], dict[str, Any]],
        get_mouse_pos_fn: Callable[[], tuple[float, float]],
    ) -> tuple[bool, str]:
        try:
            import Cocoa
            import CoreMedia as CM
            import Quartz
            import ScreenCaptureKit as SCK
        except Exception as exc:
            return False, f"ScreenCaptureKit unavailable: {exc}"

        done = threading.Event()
        box: dict[str, Any] = {}

        def on_content(content: Any, err: Any) -> None:
            box["content"] = content
            box["err"] = err
            done.set()

        try:
            SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                False, True, on_content
            )
            if not done.wait(timeout=4.0) or box.get("err") is not None:
                return False, f"SCShareableContent error: {box.get('err') or 'timeout'}"

            content = box.get("content")
            displays = list(content.displays()) if content else []
            if not displays:
                return False, "No displays returned by ScreenCaptureKit."

            info = get_display_info_fn()
            target_w = max(1, int(info["logical_width"]))
            target_h = max(1, int(info["logical_height"]))

            display = displays[0]
            filt = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
            cfg = SCK.SCStreamConfiguration.alloc().init()
            cfg.setWidth_(target_w)
            cfg.setHeight_(target_h)
            cfg.setShowsCursor_(True)
            cfg.setCapturesAudio_(False)
            cfg.setQueueDepth_(3)
            cfg.setPixelFormat_(CV_PIXEL_FORMAT_BGRA)
            cfg.setMinimumFrameInterval_(CM.CMTimeMake(1, max(1, int(round(self._fps)))))

            parent = self
            min_interval = 1.0 / max(1.0, self._fps)

            class VideoOutputDelegate(Cocoa.NSObject):
                def stream_didOutputSampleBuffer_ofType_(self, _stream, sample_buf, output_type):
                    if output_type != SCK.SCStreamOutputTypeScreen:
                        return
                    now = time.monotonic()
                    if now - parent._last_encode_ts < min_interval * 0.75:
                        return
                    try:
                        pixel_buf = CM.CMSampleBufferGetImageBuffer(sample_buf)
                        if pixel_buf is None:
                            return
                        Quartz.CVPixelBufferLockBaseAddress(
                            pixel_buf, Quartz.kCVPixelBufferLock_ReadOnly
                        )
                        try:
                            src_w = int(Quartz.CVPixelBufferGetWidth(pixel_buf))
                            src_h = int(Quartz.CVPixelBufferGetHeight(pixel_buf))
                            bpr = int(Quartz.CVPixelBufferGetBytesPerRow(pixel_buf))
                            base = Quartz.CVPixelBufferGetBaseAddress(pixel_buf)
                            if src_w <= 0 or src_h <= 0 or bpr <= 0 or base is None:
                                return
                            raw = bytes(
                                base.as_buffer(src_h * bpr)
                                if hasattr(base, "as_buffer")
                                else memoryview(base)[: src_h * bpr]
                            )
                        finally:
                            Quartz.CVPixelBufferUnlockBaseAddress(
                                pixel_buf, Quartz.kCVPixelBufferLock_ReadOnly
                            )

                        cx, cy = get_mouse_pos_fn()
                        ann_jpg, raw_jpg = encode_bgra_to_jpegs(
                            raw_bytes=raw,
                            src_width=src_w,
                            src_height=src_h,
                            bytes_per_row=bpr,
                            target_width=target_w,
                            target_height=target_h,
                            cursor_xy=(cx, cy),
                            draw_grid=True,
                        )
                        if not ann_jpg:
                            return
                        parent._last_encode_ts = now
                        parent._push_encoded_frame(
                            width=target_w,
                            height=target_h,
                            cursor_x=cx,
                            cursor_y=cy,
                            jpeg_bytes=ann_jpg,
                            raw_jpeg_bytes=raw_jpg or ann_jpg,
                            source="screencapturekit",
                        )
                    except Exception:
                        logger.debug("Frame encode skipped", exc_info=True)

            delegate = VideoOutputDelegate.alloc().init()
            stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(filt, cfg, None)
            ok, add_err = stream.addStreamOutput_type_sampleHandlerQueue_error_(
                delegate, SCK.SCStreamOutputTypeScreen, None, None
            )
            if not ok:
                return False, f"Failed to add SCStream screen output: {add_err}"

            start_done = threading.Event()
            start_box: dict[str, Any] = {}

            def on_started(err: Any) -> None:
                start_box["err"] = err
                start_done.set()

            stream.startCaptureWithCompletionHandler_(on_started)
            if not start_done.wait(timeout=4.0) or start_box.get("err") is not None:
                return False, f"SCStream start error: {start_box.get('err') or 'timeout'}"

            self._delegate = delegate
            self._stream = stream
            self._backend = "screencapturekit"
            self._running = True
            return True, "started (screencapturekit)"
        except Exception as exc:
            return False, f"ScreenCaptureKit setup failed: {exc}"

    def _start_cgdisplay_poll(
        self,
        get_display_info_fn: Callable[[], dict[str, Any]],
        get_mouse_pos_fn: Callable[[], tuple[float, float]],
    ) -> tuple[bool, str]:
        try:
            import Quartz
        except Exception as exc:
            return False, f"Quartz unavailable: {exc}"

        main_id = Quartz.CGMainDisplayID()
        probe_img = Quartz.CGDisplayCreateImage(main_id)
        if probe_img is None:
            return False, "CGDisplayCreateImage returned None."

        stop_ev = threading.Event()
        self._poll_stop = stop_ev
        interval = 1.0 / max(1.0, self._fps)

        def loop() -> None:
            while not stop_ev.is_set():
                t0 = time.monotonic()
                try:
                    info = get_display_info_fn()
                    tw = max(1, int(info["logical_width"]))
                    th = max(1, int(info["logical_height"]))
                    cg_img = Quartz.CGDisplayCreateImage(Quartz.CGMainDisplayID())
                    if cg_img is not None:
                        cx, cy = get_mouse_pos_fn()
                        ann_jpg, raw_jpg = encode_cgimage_to_jpegs(
                            cg_img,
                            target_width=tw,
                            target_height=th,
                            cursor_xy=(cx, cy),
                            draw_grid=True,
                        )
                        if ann_jpg:
                            self._push_encoded_frame(
                                width=tw,
                                height=th,
                                cursor_x=cx,
                                cursor_y=cy,
                                jpeg_bytes=ann_jpg,
                                raw_jpeg_bytes=raw_jpg or ann_jpg,
                                source="cgdisplay",
                            )
                except Exception:
                    logger.debug("CGDisplay poll frame failed", exc_info=True)
                elapsed = time.monotonic() - t0
                stop_ev.wait(max(0.05, interval - elapsed))

        t = threading.Thread(target=loop, name="jarvis-live-screen", daemon=True)
        self._poll_thread = t
        self._backend = "cgdisplay"
        self._running = True
        t.start()
        return True, "started (cgdisplay)"

    def _push_encoded_frame(
        self,
        width: int,
        height: int,
        cursor_x: float,
        cursor_y: float,
        jpeg_bytes: bytes,
        raw_jpeg_bytes: bytes,
        source: str,
    ) -> LiveScreenFrame:
        now = time.monotonic()
        with self._lock:
            self._seq += 1
            frame = LiveScreenFrame(
                seq=self._seq,
                timestamp=now,
                wall_time=time.time(),
                width=width,
                height=height,
                cursor_x=float(cursor_x),
                cursor_y=float(cursor_y),
                jpeg_bytes=jpeg_bytes,
                raw_jpeg_bytes=raw_jpeg_bytes,
                source=source,
            )
            self._frames.append(frame)
            self._frame_cond.notify_all()

        if self._mirror_path is not None and (now - self._last_mirror_ts >= 0.45):
            self._last_mirror_ts = now
            self._write_atomic(self._mirror_path, jpeg_bytes)

        cb = self._on_frame
        if cb is not None:
            try:
                cb(frame)
            except Exception:
                pass
        return frame

    def inject_frame(
        self,
        width: int,
        height: int,
        cursor_x: float,
        cursor_y: float,
        jpeg_bytes: bytes = b"\xff\xd8\xff\xe0liveframe",
        raw_jpeg_bytes: bytes | None = None,
        source: str = "synthetic",
    ) -> LiveScreenFrame:
        """Push a frame into the in-memory live buffer (used for tests and diagnostics)."""
        self._running = True
        if self._backend == "inactive":
            self._backend = source
        return self._push_encoded_frame(
            width=width,
            height=height,
            cursor_x=cursor_x,
            cursor_y=cursor_y,
            jpeg_bytes=jpeg_bytes,
            raw_jpeg_bytes=raw_jpeg_bytes or jpeg_bytes,
            source=source,
        )

    @staticmethod
    def _write_atomic(path: Path, data: bytes) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        except OSError:
            pass

    def get_latest_frame(self, max_age_seconds: float | None = 0.8) -> LiveScreenFrame | None:
        with self._lock:
            if not self._frames:
                return None
            frame = self._frames[-1]
            if max_age_seconds is not None and (time.monotonic() - frame.timestamp) > max_age_seconds:
                return None
            return frame

    def get_recent_frames(self, count: int = 3) -> list[LiveScreenFrame]:
        with self._lock:
            if count <= 0:
                return []
            return list(self._frames)[-count:]

    def wait_for_frame(
        self,
        after_seq: int = 0,
        timeout: float = 0.5,
    ) -> LiveScreenFrame | None:
        """Block until a frame newer than `after_seq` arrives or timeout elapses."""
        deadline = time.monotonic() + max(0.02, float(timeout))
        with self._lock:
            while True:
                if self._frames and self._frames[-1].seq > after_seq:
                    return self._frames[-1]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self._frames[-1] if self._frames else None
                self._frame_cond.wait(timeout=remaining)

    def capture_to_path(
        self,
        output_path: Path,
        draw_grid: bool = True,
        max_age_seconds: float = 0.55,
    ) -> dict[str, Any] | None:
        """Serve the freshest in-memory stream frame onto `output_path` without subprocess lag."""
        frame = self.get_latest_frame(max_age_seconds=max_age_seconds)
        if frame is None and self._running:
            frame = self.wait_for_frame(after_seq=self.latest_seq, timeout=0.45)
        if frame is None:
            return None

        payload = frame.jpeg_bytes if draw_grid else frame.raw_jpeg_bytes
        self._write_atomic(output_path, payload)
        age_ms = round((time.monotonic() - frame.timestamp) * 1000.0, 1)
        return {
            "status": "stream_frame",
            "stream_active": True,
            "stream_backend": frame.source,
            "frame_seq": frame.seq,
            "frame_age_ms": age_ms,
            "path": str(output_path),
            "width": frame.width,
            "height": frame.height,
            "cursor_x": round(frame.cursor_x, 1),
            "cursor_y": round(frame.cursor_y, 1),
            "coordinate_space": "logical",
        }

    def stop(self) -> None:
        """Stop ScreenCaptureKit or Quartz continuous capture cleanly."""
        self._on_frame = None
        if self._poll_stop is not None:
            self._poll_stop.set()
            if self._poll_thread is not None and self._poll_thread.is_alive():
                self._poll_thread.join(timeout=1.5)
        self._poll_stop = None
        self._poll_thread = None

        if self._stream is not None:
            done = threading.Event()
            try:
                self._stream.stopCaptureWithCompletionHandler_(lambda _err: done.set())
                done.wait(timeout=2.5)
            except Exception:
                pass
        self._stream = None
        self._delegate = None
        self._running = False
        self._backend = "inactive"


class GeminiLiveVisionBridge:
    """Optional real-time Gemini Live API video-input forwarder fed by LiveScreenStream."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-4-live",
        max_fps: float = 1.5,
    ) -> None:
        self.api_key = api_key.strip()
        self.model = model.strip() or "gemini-4-live"
        self.min_interval = 1.0 / max(0.2, min(5.0, float(max_fps)))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._latest_frame: LiveScreenFrame | None = None
        self._last_sent_seq = 0
        self._last_send_ts = 0.0
        self._wake = threading.Event()
        self.connected = False
        self.frames_sent = 0
        self.last_error = ""

    def push_frame(self, frame: LiveScreenFrame) -> None:
        now = time.monotonic()
        if (now - self._last_send_ts) < self.min_interval:
            return
        self._latest_frame = frame
        self._wake.set()

    def start(self) -> bool:
        if not self.api_key:
            self.last_error = "No Gemini API key configured."
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._run_loop()),
            name="jarvis-gemini-live-vision",
            daemon=True,
        )
        self._thread.start()
        return True

    async def _run_loop(self) -> None:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=self.api_key)
            cfg = types.LiveConnectConfig(response_modalities=["TEXT"])
            async with client.aio.live.connect(model=self.model, config=cfg) as session:
                self.connected = True
                while not self._stop_event.is_set():
                    await asyncio.to_thread(self._wake.wait, 0.5)
                    self._wake.clear()
                    frame = self._latest_frame
                    if frame is None or frame.seq <= self._last_sent_seq:
                        continue
                    self._last_sent_seq = frame.seq
                    self._last_send_ts = time.monotonic()
                    await session.send_realtime_input(
                        video=types.Blob(data=frame.raw_jpeg_bytes, mime_type="image/jpeg")
                    )
                    self.frames_sent += 1
        except Exception as exc:
            self.last_error = str(exc)
            logger.debug("Gemini Live vision bridge stopped: %s", exc)
        finally:
            self.connected = False

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None


_SCREEN_STREAM_LOCK = threading.Lock()
_SHARED_SCREEN_STREAM: LiveScreenStream | None = None


def get_shared_screen_stream() -> LiveScreenStream:
    """Return the process-wide shared continuous LiveScreenStream."""
    global _SHARED_SCREEN_STREAM
    with _SCREEN_STREAM_LOCK:
        if _SHARED_SCREEN_STREAM is None:
            _SHARED_SCREEN_STREAM = LiveScreenStream()
        return _SHARED_SCREEN_STREAM


def verify_cursor_convergence(
    target_x: float,
    target_y: float,
    stream: LiveScreenStream | None = None,
    pre_seq: int = 0,
    max_error_pt: float = 2.0,
) -> dict[str, Any]:
    """Closed-loop check: verify Quartz + live stream cursor converged onto (target_x, target_y)."""
    import Quartz
    from jarvis.ui_control import JARVIS_EVENT_TAG, get_mouse_position

    tx, ty = float(target_x), float(target_y)
    actual_x, actual_y = get_mouse_position()
    err_pt = math.hypot(actual_x - tx, actual_y - ty)

    for _ in range(2):
        if err_pt <= 0.5:
            break
        Quartz.CGWarpMouseCursorPosition((tx, ty))
        ev = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventMouseMoved, (tx, ty), Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(0.015)
        actual_x, actual_y = get_mouse_position()
        err_pt = math.hypot(actual_x - tx, actual_y - ty)

    live_frame_seq: int | None = None
    live_cursor_error_pt: float | None = None
    if stream is not None and stream.is_running:
        frame = stream.wait_for_frame(after_seq=pre_seq, timeout=0.35)
        if frame is not None:
            live_frame_seq = frame.seq
            live_cursor_error_pt = round(math.hypot(frame.cursor_x - tx, frame.cursor_y - ty), 2)

    verified = err_pt <= max_error_pt
    return {
        "closed_loop_verified": verified,
        "cursor_error_pt": round(err_pt, 2),
        "actual_x": round(actual_x, 1),
        "actual_y": round(actual_y, 1),
        "live_frame_seq": live_frame_seq,
        "live_cursor_error_pt": live_cursor_error_pt,
    }
