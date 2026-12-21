"""Background awareness: async tasks, timed reminders, and proactive macOS notifications."""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)


def send_macos_notification(title: str, message: str, sound: str = "Glass") -> None:
    """Display a native macOS notification banner without blocking."""
    safe_title = title.replace('"', '\\"')[:80]
    safe_msg = message.replace('"', '\\"')[:220]
    script = f'display notification "{safe_msg}" with title "{safe_title}" sound name "{sound}"'
    try:
        subprocess.Popen(
            ["/usr/bin/osascript", "-e", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


@dataclass
class BackgroundTask:
    id: str
    kind: str  # "command" or "reminder"
    name: str
    status: str  # "running", "scheduled", "completed", "failed", "cancelled"
    created_at: str
    detail: str = ""
    returncode: int | None = None
    output: str = ""


class BackgroundManager:
    """Runs background shell tasks, timers, and proactive system watchers."""

    def __init__(
        self,
        on_notify: Callable[[str, str], None] | None = None,
        user_title: str = "sir",
    ) -> None:
        self._on_notify = on_notify
        self.user_title = user_title
        self._lock = threading.Lock()
        self._tasks: dict[str, BackgroundTask] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._watcher_stop = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._low_battery_alerted = False

    def set_on_notify(self, callback: Callable[[str, str], None]) -> None:
        self._on_notify = callback

    def start_watcher(self, interval_seconds: float = 60.0) -> None:
        if self._watcher_thread is not None and self._watcher_thread.is_alive():
            return
        self._watcher_stop.clear()

        def loop() -> None:
            while not self._watcher_stop.wait(interval_seconds):
                self._check_battery()

        self._watcher_thread = threading.Thread(target=loop, daemon=True)
        self._watcher_thread.start()

    def stop_all(self) -> None:
        self._watcher_stop.set()
        with self._lock:
            timers = list(self._timers.values())
            self._timers.clear()
            procs = list(self._procs.values())
            self._procs.clear()
        for t in timers:
            t.cancel()
        for p in procs:
            if p.poll() is None:
                p.terminate()

    def run_task(self, name: str, command: str) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:8]
        task = BackgroundTask(
            id=task_id,
            kind="command",
            name=name.strip() or command[:40],
            status="running",
            created_at=time.strftime("%H:%M:%S"),
            detail=command,
        )
        with self._lock:
            self._tasks[task_id] = task

        def worker() -> None:
            try:
                proc = subprocess.Popen(
                    ["/bin/zsh", "-lc", command],
                    cwd=str(Path.home()),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                with self._lock:
                    self._procs[task_id] = proc
                stdout, stderr = proc.communicate(timeout=900)
                with self._lock:
                    self._procs.pop(task_id, None)
                    if task.status == "cancelled":
                        return
                    task.returncode = proc.returncode
                    task.output = (stdout or stderr or "").strip()[:1500]
                    task.status = "completed" if proc.returncode == 0 else "failed"

                if proc.returncode == 0:
                    msg = f"Background task '{task.name}' finished cleanly, {self.user_title}."
                else:
                    msg = f"Background task '{task.name}' finished with exit code {proc.returncode}, {self.user_title}."
                self._emit_notification("J.A.R.V.I.S. Task Complete", msg)
            except subprocess.TimeoutExpired:
                with self._lock:
                    proc = self._procs.pop(task_id, None)
                    if proc is not None and proc.poll() is None:
                        proc.kill()
                    task.status = "failed"
                    task.output = "Timed out after 15 minutes."
                self._emit_notification(
                    "J.A.R.V.I.S. Task Timed Out",
                    f"Background task '{task.name}' timed out, {self.user_title}.",
                )
            except Exception as exc:
                with self._lock:
                    self._procs.pop(task_id, None)
                    task.status = "failed"
                    task.output = str(exc)

        threading.Thread(target=worker, daemon=True).start()
        return {"status": "started", "task_id": task_id, "name": task.name}

    def schedule_reminder(self, message: str, delay_seconds: float) -> dict[str, Any]:
        delay = max(1.0, float(delay_seconds))
        task_id = uuid.uuid4().hex[:8]
        due_str = time.strftime("%I:%M %p", time.localtime(time.time() + delay))
        task = BackgroundTask(
            id=task_id,
            kind="reminder",
            name=message.strip()[:60],
            status="scheduled",
            created_at=time.strftime("%H:%M:%S"),
            detail=f"Due at {due_str}",
        )

        def fire() -> None:
            with self._lock:
                self._timers.pop(task_id, None)
                if task.status == "cancelled":
                    return
                task.status = "completed"
            self._emit_notification(
                "J.A.R.V.I.S. Reminder",
                f"Reminder for you, {self.user_title}: {message}",
            )

        timer = threading.Timer(delay, fire)
        timer.daemon = True
        with self._lock:
            self._tasks[task_id] = task
            self._timers[task_id] = timer
        timer.start()
        return {
            "status": "scheduled",
            "task_id": task_id,
            "message": message,
            "delay_seconds": delay,
            "due_at": due_str,
        }

    def cancel_task(self, task_id: str) -> dict[str, str]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return {"error": f"No background task or reminder with ID '{task_id}'."}
            task.status = "cancelled"
            timer = self._timers.pop(task_id, None)
            proc = self._procs.pop(task_id, None)
        if timer is not None:
            timer.cancel()
        if proc is not None and proc.poll() is None:
            proc.terminate()
        return {"status": "cancelled", "task_id": task_id}

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._tasks.values())[-20:]
        return [
            {
                "id": t.id,
                "kind": t.kind,
                "name": t.name,
                "status": t.status,
                "created_at": t.created_at,
                "detail": t.detail,
                "returncode": t.returncode,
                "output": t.output[:400],
            }
            for t in reversed(items)
        ]

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._tasks.values() if t.status in ("running", "scheduled"))

    def _check_battery(self) -> None:
        try:
            out = subprocess.check_output(["/usr/bin/pmset", "-g", "batt"], text=True, timeout=3)
            match = re.search(r"(\d+)%;\s*([^;]+);", out)
            if not match:
                return
            pct = int(match.group(1))
            state = match.group(2).strip().lower()
            if "discharging" in state and pct <= 20:
                if not self._low_battery_alerted:
                    self._low_battery_alerted = True
                    self._emit_notification(
                        "J.A.R.V.I.S. Power Alert",
                        f"Battery is down to {pct} percent, {self.user_title}. You may want to plug in.",
                    )
            elif pct >= 25 or "charging" in state or "ac attached" in out.lower():
                self._low_battery_alerted = False
        except Exception:
            pass

    def _emit_notification(self, title: str, message: str) -> None:
        send_macos_notification(title, message)
        if self._on_notify is not None:
            try:
                self._on_notify(title, message)
            except Exception:
                logger.debug("Notification callback error", exc_info=True)
