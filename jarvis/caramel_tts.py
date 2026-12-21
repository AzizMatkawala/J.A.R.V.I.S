"""JARVIS bridge for local Caramel-2 Apple Silicon MLX speech synthesis."""

from __future__ import annotations

import base64
import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_CARAMEL_DIR = Path.home() / ".jarvis" / "caramel-2"
CARAMEL_VOICES = ("caramel-2-male", "caramel-2-female")
CARAMEL_STYLES = ("normal", "thinking", "happy", "excited", "serious", "shout")


def infer_caramel_tone(text: str, default_tone: str = "auto") -> str:
    """Choose an expressive Caramel-2 delivery tone when `default_tone` is 'auto'."""
    norm = (default_tone or "auto").strip().lower()
    if norm in CARAMEL_STYLES:
        return norm
    lowered = text.lower()
    if any(
        tok in lowered
        for tok in (
            "apologies",
            "sorry",
            "failed",
            "error",
            "blocked",
            "permission",
            "offline",
            "unavailable",
            "warning",
            "out of bounds",
        )
    ):
        return "serious"
    if any(
        tok in lowered
        for tok in ("let me check", "checking", "one moment", "hmm", "let's see", "Wait")
    ):
        return "thinking"
    if "!" in text or any(tok in lowered for tok in ("good morning", "welcome", "great", "done, sir")):
        return "happy"
    return "normal"


def split_for_caramel(text: str) -> list[str]:
    """Split text into compact 1-2 sentence chunks (Caramel-2 works best on shorter lines)."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p.strip()]
    if not parts:
        return [text.strip()] if text.strip() else []
    merged: list[str] = []
    for part in parts:
        if merged and (len(merged[-1]) + len(part)) < 130:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


class CaramelTTSClient:
    """Manages an isolated persistent Caramel-2 worker process for streaming 48kHz synthesis."""

    def __init__(
        self,
        caramel_dir: Path | str = DEFAULT_CARAMEL_DIR,
        weights_dir: Path | str | None = None,
        python_bin: Path | str | None = None,
    ) -> None:
        self.caramel_dir = Path(caramel_dir).expanduser()
        self.weights_dir = (
            Path(weights_dir).expanduser()
            if weights_dir
            else (self.caramel_dir / "weights")
        )
        self.python_bin = (
            Path(python_bin).expanduser()
            if python_bin
            else (self.caramel_dir / ".venv" / "bin" / "python")
        )
        self._worker_script = Path(__file__).resolve().parent / "caramel_worker.py"
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._req_id = 0
        self._last_error = ""

    def is_installed(self) -> bool:
        needed = ("config.json", "tokenizer.json", "model.safetensors", "vocoder.safetensors", "voices.safetensors")
        return (
            self.python_bin.exists()
            and (self.caramel_dir / "caramel.py").exists()
            and all((self.weights_dir / name).exists() for name in needed)
        )

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def status(self) -> dict[str, Any]:
        return {
            "installed": self.is_installed(),
            "loaded": self.is_loaded,
            "caramel_dir": str(self.caramel_dir),
            "weights_dir": str(self.weights_dir),
            "last_error": self._last_error or None,
        }

    def _ensure_worker(self) -> subprocess.Popen[str]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            if not self.is_installed():
                raise RuntimeError(
                    f"Caramel-2 model files or Python 3.12 venv missing under {self.caramel_dir}."
                )
            cmd = [
                str(self.python_bin),
                str(self._worker_script),
                "--caramel-dir",
                str(self.caramel_dir),
                "--weights-dir",
                str(self.weights_dir),
            ]
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            assert proc.stdout is not None
            ready_line = proc.stdout.readline().strip()
            if not ready_line:
                err_txt = proc.stderr.read() if proc.stderr else ""
                proc.kill()
                raise RuntimeError(f"Caramel-2 worker failed to start: {err_txt[:300]}")
            ready = json.loads(ready_line)
            if ready.get("event") != "ready":
                proc.kill()
                raise RuntimeError(f"Unexpected Caramel-2 handshake: {ready}")
            self._proc = proc
            self._last_error = ""
            return proc

    def stream_chunks(
        self,
        text: str,
        voice: str = "caramel-2-male",
        style: str = "normal",
        steps: int = 7,
        seed: int = 697,
        stop_event: threading.Event | None = None,
    ) -> Iterator[tuple[int, np.ndarray]]:
        """Yield `(sample_rate, float32_pcm)` chunks in real time from Caramel-2."""
        proc = self._ensure_worker()
        with self._lock:
            self._req_id += 1
            req_id = self._req_id
            payload = {
                "id": req_id,
                "cmd": "stream",
                "text": text,
                "voice": voice if voice in CARAMEL_VOICES else "caramel-2-male",
                "style": style if style in CARAMEL_STYLES else "normal",
                "steps": int(steps),
                "seed": int(seed),
            }
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            proc.stdin.flush()

            while True:
                if stop_event is not None and stop_event.is_set():
                    # Reset worker mid-stream on user interruption so playback cuts off immediately.
                    self.unload_locked()
                    return
                raw = proc.stdout.readline()
                if not raw:
                    self._proc = None
                    raise RuntimeError("Caramel-2 worker exited unexpectedly during synthesis.")
                msg = json.loads(raw)
                ev = msg.get("event")
                if ev == "chunk":
                    pcm = np.frombuffer(base64.b64decode(msg["b64"]), dtype=np.float32).copy()
                    if pcm.size > 0:
                        yield int(msg.get("sr", 48000)), pcm
                elif ev == "done":
                    return
                elif ev == "error":
                    err_msg = str(msg.get("error") or "Caramel-2 synthesis failed")
                    self._last_error = err_msg
                    raise RuntimeError(err_msg)

    def synthesize_wav(
        self,
        text: str,
        output_path: Path,
        voice: str = "caramel-2-male",
        style: str = "normal",
        best_of: int = 1,
        steps: int = 12,
        seed: int = 697,
    ) -> dict[str, Any]:
        """Generate a mastered 48kHz WAV file via Caramel-2."""
        proc = self._ensure_worker()
        with self._lock:
            self._req_id += 1
            req_id = self._req_id
            payload = {
                "id": req_id,
                "cmd": "generate",
                "text": text,
                "voice": voice if voice in CARAMEL_VOICES else "caramel-2-male",
                "style": style if style in CARAMEL_STYLES else "normal",
                "best_of": int(best_of),
                "steps": int(steps),
                "seed": int(seed),
                "output": str(output_path),
            }
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            proc.stdin.flush()
            raw = proc.stdout.readline()
            if not raw:
                self._proc = None
                raise RuntimeError("Caramel-2 worker exited unexpectedly during generation.")
            msg = json.loads(raw)
            if msg.get("event") == "error":
                raise RuntimeError(str(msg.get("error") or "Generation failed"))
            return msg

    def unload_locked(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.poll() is None:
                if self._proc.stdin is not None:
                    self._proc.stdin.write('{"cmd":"shutdown"}\n')
                    self._proc.stdin.flush()
                self._proc.wait(timeout=1.5)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._proc = None

    def unload(self) -> None:
        """Terminate the worker subprocess and release Caramel-2 unified memory."""
        with self._lock:
            self.unload_locked()
