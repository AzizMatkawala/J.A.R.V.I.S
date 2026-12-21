"""Reusable local desktop workflows inspired by Opensky (`save_workflow` / `run_workflow`)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jarvis.tools import ToolExecutor


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")[:48]


class WorkflowStore:
    """Stores named sequences of JARVIS tool calls under ~/.jarvis/workflows.json."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def list_workflows(self) -> list[dict[str, Any]]:
        data = self._load()
        return [
            {
                "id": wf_id,
                "name": entry.get("name", wf_id),
                "step_count": len(entry.get("steps") or []),
                "updated_at": entry.get("updated_at", ""),
            }
            for wf_id, entry in sorted(data.items())
        ]

    def save_workflow(self, name: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        wf_id = _slug(name)
        if not wf_id:
            return {"error": "Workflow name cannot be empty."}
        if not isinstance(steps, list) or not steps:
            return {"error": "Workflow steps must be a non-empty list of {tool, args} objects."}
        clean_steps: list[dict[str, Any]] = []
        for idx, step in enumerate(steps[:20]):
            if not isinstance(step, dict) or not step.get("tool"):
                return {"error": f"Step {idx + 1} must include a 'tool' name."}
            clean_steps.append(
                {
                    "tool": str(step["tool"]).strip(),
                    "args": step.get("args") if isinstance(step.get("args"), dict) else {},
                }
            )
        data = self._load()
        data[wf_id] = {
            "name": name.strip()[:64],
            "steps": clean_steps,
            "updated_at": time.strftime("%Y-%m-%d %H:%M"),
        }
        self._save(data)
        return {"status": "saved", "id": wf_id, "name": data[wf_id]["name"], "step_count": len(clean_steps)}

    def delete_workflow(self, name: str) -> dict[str, Any]:
        wf_id = _slug(name)
        data = self._load()
        if wf_id not in data:
            return {"error": f"Workflow '{name}' not found."}
        removed = data.pop(wf_id)
        self._save(data)
        return {"status": "deleted", "id": wf_id, "name": removed.get("name", wf_id)}

    def run_workflow(self, name: str, executor: ToolExecutor) -> dict[str, Any]:
        wf_id = _slug(name)
        data = self._load()
        entry = data.get(wf_id)
        if entry is None:
            # Fuzzy substring fallback
            for k, v in data.items():
                if wf_id and (wf_id in k or wf_id in _slug(str(v.get("name", "")))):
                    wf_id, entry = k, v
                    break
        if entry is None:
            return {"error": f"No workflow matching '{name}' found.", "available": [v.get("name", k) for k, v in data.items()]}

        results: list[dict[str, Any]] = []
        for idx, step in enumerate(entry.get("steps") or []):
            if executor.abort_event.is_set():
                return {
                    "status": "aborted",
                    "workflow": entry.get("name", wf_id),
                    "completed_steps": idx,
                    "results": results,
                }
            raw = executor.run(str(step["tool"]), dict(step.get("args") or {}))
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"raw": raw}
            results.append({"step": idx + 1, "tool": step["tool"], "result": parsed})
            if isinstance(parsed, dict) and (parsed.get("aborted") or parsed.get("error")):
                return {
                    "status": "stopped_on_step",
                    "workflow": entry.get("name", wf_id),
                    "step": idx + 1,
                    "results": results,
                }
        return {
            "status": "completed",
            "workflow": entry.get("name", wf_id),
            "step_count": len(results),
            "results": results,
        }
