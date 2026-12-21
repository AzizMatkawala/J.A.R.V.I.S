"""Capture live macOS system audio (YouTube, Reels, Spotify, calls) via ScreenCaptureKit."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any, Callable

import numpy as np

from jarvis.ui_control import has_screen_capture_permission

logger = logging.getLogger(__name__)

SYSTEM_SAMPLE_RATE = 16000


class SystemAudioCapture:
    """Streams macOS system audio at 16kHz mono float32 using ScreenCaptureKit."""

    def __init__(self, max_buffer_seconds: float = 20.0) -> None:
        self._max_samples = int(max_buffer_seconds * SYSTEM_SAMPLE_RATE)
        self._lock = threading.Lock()
        self._samples: deque[float] = deque(maxlen=self._max_samples)
        self._stream: Any = None
        self._output_delegate: Any = None
        self._running = False
        self._on_pcm16_chunk: Callable[[bytes], None] | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self, on_pcm16_chunk: Callable[[bytes], None] | None = None) -> tuple[bool, str]:
        """Start background ScreenCaptureKit system audio capture."""
        if self._running:
            self._on_pcm16_chunk = on_pcm16_chunk
            return True, "already_running"

        if not has_screen_capture_permission():
            return False, "Screen Recording permission is required to listen to Mac system audio."

        import Cocoa
        import CoreMedia as CM
        import objc
        import ScreenCaptureKit as SCK

        self._on_pcm16_chunk = on_pcm16_chunk
        done = threading.Event()
        content_box: dict[str, Any] = {}

        def on_content(content: Any, err: Any) -> None:
            content_box["content"] = content
            content_box["err"] = err
            done.set()

        SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            False, True, on_content
        )
        if not done.wait(timeout=5.0) or content_box.get("err") is not None:
            return False, f"Could not query displays: {content_box.get('err')}"

        content = content_box.get("content")
        displays = list(content.displays()) if content else []
        if not displays:
            return False, "No active display found for ScreenCaptureKit."

        display = displays[0]
        filt = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setCapturesAudio_(True)
        cfg.setExcludesCurrentProcessAudio_(True)
        cfg.setSampleRate_(SYSTEM_SAMPLE_RATE)
        cfg.setChannelCount_(1)
        # Keep video overhead negligible when only capturing system audio.
        cfg.setWidth_(2)
        cfg.setHeight_(2)
        cfg.setMinimumFrameInterval_(CM.CMTimeMake(1, 1))

        parent = self

        class AudioOutputDelegate(Cocoa.NSObject):
            def stream_didOutputSampleBuffer_ofType_(self, _stream, sample_buf, output_type):
                if output_type != SCK.SCStreamOutputTypeAudio:
                    return
                try:
                    block_buf = CM.CMSampleBufferGetDataBuffer(sample_buf)
                    if block_buf is None:
                        return
                    length = int(CM.CMBlockBufferGetDataLength(block_buf))
                    if length <= 0:
                        return
                    err, raw = CM.CMBlockBufferCopyDataBytes(block_buf, 0, length, None)
                    if err != 0 or not raw:
                        return
                    arr = np.frombuffer(raw, dtype=np.float32)
                    if arr.size == 0:
                        return
                    with parent._lock:
                        parent._samples.extend(arr.tolist())
                    cb = parent._on_pcm16_chunk
                    if cb is not None:
                        clipped = np.clip(arr, -1.0, 1.0)
                        pcm16 = (clipped * 32767.0).astype("<i2").tobytes()
                        cb(pcm16)
                except Exception:
                    pass

        delegate = AudioOutputDelegate.alloc().init()
        stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(
            filt, cfg, None
        )
        ok, add_err = stream.addStreamOutput_type_sampleHandlerQueue_error_(
            delegate, SCK.SCStreamOutputTypeAudio, None, None
        )
        if not ok:
            return False, f"Failed to attach audio output: {add_err}"

        start_done = threading.Event()
        start_box: dict[str, Any] = {}

        def on_started(err: Any) -> None:
            start_box["err"] = err
            start_done.set()

        stream.startCaptureWithCompletionHandler_(on_started)
        if not start_done.wait(timeout=5.0) or start_box.get("err") is not None:
            return False, f"Failed to start audio capture: {start_box.get('err')}"

        self._output_delegate = delegate
        self._stream = stream
        self._running = True
        return True, "started"

    def stop(self) -> None:
        """Stop background system audio capture."""
        self._on_pcm16_chunk = None
        if not self._running or self._stream is None:
            self._running = False
            return
        done = threading.Event()
        try:
            self._stream.stopCaptureWithCompletionHandler_(lambda _err: done.set())
            done.wait(timeout=3.0)
        except Exception:
            pass
        self._stream = None
        self._output_delegate = None
        self._running = False

    def clear_buffer(self) -> None:
        with self._lock:
            self._samples.clear()

    def snapshot_recent(self, seconds: float = 8.0) -> np.ndarray:
        """Return up to the last `seconds` of buffered 16kHz float32 system audio."""
        count = max(1, int(seconds * SYSTEM_SAMPLE_RATE))
        with self._lock:
            if not self._samples:
                return np.zeros(0, dtype=np.float32)
            data = list(self._samples)[-count:]
        return np.array(data, dtype=np.float32)

    def capture_clip(self, seconds: float = 6.0) -> tuple[np.ndarray | None, str]:
        """Capture `seconds` of live Mac speaker output (starting capture temporarily if needed)."""
        duration = max(1.5, min(20.0, float(seconds)))
        started_here = False
        if not self._running:
            ok, msg = self.start()
            if not ok:
                return None, msg
            started_here = True

        try:
            self.clear_buffer()
            time.sleep(duration)
            audio = self.snapshot_recent(duration)
            if audio.size == 0:
                return None, "No system audio was captured (nothing appears to be playing)."
            rms = float(np.sqrt(np.mean(np.square(audio))))
            if rms < 0.0005:
                return None, "Mac system audio is silent right now."
            return audio, "ok"
        finally:
            if started_here:
                self.stop()
