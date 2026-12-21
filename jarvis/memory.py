"""Persistent user preferences, life timeline, and cross-session context memory for JARVIS."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any


class MemoryStore:
    """Stores durable preferences, life events, session highlights, and custom rules."""

    def __init__(self, memory_file: Path, instructions_file: Path) -> None:
        self.memory_file = memory_file
        self.instructions_file = instructions_file

    def load_instructions(self) -> str:
        if not self.instructions_file.exists():
            return ""
        try:
            return self.instructions_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def save_instructions(self, text: str) -> str:
        self.instructions_file.parent.mkdir(parents=True, exist_ok=True)
        cleaned = text.strip()
        self.instructions_file.write_text(
            (cleaned + "\n") if cleaned else "",
            encoding="utf-8",
        )
        return "Updated custom instructions."

    def _load_store(self) -> dict[str, Any]:
        default: dict[str, Any] = {
            "preferences": {},
            "life_events": [],
            "session_notes": [],
        }
        if not self.memory_file.exists():
            return default
        try:
            raw = json.loads(self.memory_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default
        if not isinstance(raw, dict):
            return default

        # Migrate legacy flat dict format cleanly.
        if "preferences" not in raw and "life_events" not in raw and "session_notes" not in raw:
            return {
                "preferences": raw,
                "life_events": [],
                "session_notes": [],
            }
        return {
            "preferences": raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {},
            "life_events": raw.get("life_events") if isinstance(raw.get("life_events"), list) else [],
            "session_notes": raw.get("session_notes") if isinstance(raw.get("session_notes"), list) else [],
        }

    def _save_store(self, store: dict[str, Any]) -> None:
        self.memory_file.parent.mkdir(parents=True, exist_ok=True)
        self.memory_file.write_text(
            json.dumps(store, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def list_memories(self) -> dict[str, Any]:
        """Return saved preference facts (compatible with prior dict interface)."""
        return self._load_store()["preferences"]

    def list_all(self) -> dict[str, Any]:
        """Return full structured store (preferences, life_events, session_notes)."""
        return self._load_store()

    def save_memory(self, key: str, value: str) -> dict[str, Any]:
        clean_key = key.strip().lower().replace(" ", "_")[:64]
        clean_val = value.strip()[:500]
        if not clean_key or not clean_val:
            return {"error": "Both 'key' and 'value' are required."}
        store = self._load_store()
        store["preferences"][clean_key] = {
            "value": clean_val,
            "updated_at": time.strftime("%Y-%m-%d %H:%M"),
        }
        self._save_store(store)
        return {"status": "saved", "key": clean_key, "value": clean_val}

    def log_life_event(self, summary: str, category: str = "life") -> dict[str, Any]:
        clean_summary = summary.strip()[:500]
        if not clean_summary:
            return {"error": "summary cannot be empty."}
        clean_cat = (category.strip().lower() or "life")[:32]
        store = self._load_store()
        entry = {
            "id": uuid.uuid4().hex[:8],
            "timestamp": time.strftime("%Y-%m-%d %H:%M"),
            "category": clean_cat,
            "summary": clean_summary,
        }
        store["life_events"].append(entry)
        store["life_events"] = store["life_events"][-150:]
        self._save_store(store)
        return {"status": "logged", **entry}

    def record_turn(self, user_text: str, jarvis_reply: str) -> None:
        """Persist condensed turn context so JARVIS remembers across restarts."""
        u = " ".join(user_text.split())[:220]
        j = " ".join(jarvis_reply.split())[:240]
        if not u:
            return
        store = self._load_store()
        store["session_notes"].append(
            {
                "timestamp": time.strftime("%Y-%m-%d %H:%M"),
                "user": u,
                "jarvis": j,
            }
        )
        store["session_notes"] = store["session_notes"][-40:]
        self._save_store(store)

    def search_memory(self, query: str) -> dict[str, Any]:
        tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
        store = self._load_store()
        if not tokens:
            return {
                "preferences": store["preferences"],
                "life_events": store["life_events"][-10:],
                "recent_context": store["session_notes"][-8:],
            }

        prefs = {
            k: v
            for k, v in store["preferences"].items()
            if tokens & set(re.findall(r"[a-z0-9]+", f"{k} {v}".lower()))
        }
        events = [
            ev
            for ev in store["life_events"]
            if tokens & set(re.findall(r"[a-z0-9]+", f"{ev.get('category', '')} {ev.get('summary', '')}".lower()))
        ]
        turns = [
            t
            for t in store["session_notes"]
            if tokens & set(re.findall(r"[a-z0-9]+", f"{t.get('user', '')} {t.get('jarvis', '')}".lower()))
        ]
        return {
            "preferences": prefs,
            "life_events": events[-15:],
            "recent_context": turns[-10:],
        }

    def forget_memory(self, key: str) -> dict[str, Any]:
        clean_key = key.strip().lower().replace(" ", "_")
        store = self._load_store()
        if clean_key in store["preferences"]:
            store["preferences"].pop(clean_key)
            self._save_store(store)
            return {"status": "forgotten", "key": clean_key}
        before = len(store["life_events"])
        store["life_events"] = [e for e in store["life_events"] if e.get("id") != key.strip()]
        if len(store["life_events"]) < before:
            self._save_store(store)
            return {"status": "forgotten", "id": key.strip()}
        return {"error": f"No saved memory or life event found for '{key}'."}

    def reset_memories(self) -> dict[str, str]:
        self._save_store({"preferences": {}, "life_events": [], "session_notes": []})
        return {"status": "reset"}

    def format_for_prompt(self, query: str = "", max_tokens: int = 250) -> str:
        """Render custom instructions plus relevance/recency-scored memories within a tight token budget."""
        sections: list[str] = []
        instructions = self.load_instructions()
        if instructions:
            sections.append(f"User custom instructions:\n{instructions}")

        store = self._load_store()
        query_tokens = set(re.findall(r"[a-z0-9]+", (query or "").lower()))
        char_budget = max(240, int(max_tokens) * 4)
        used_chars = 0

        def _score_entry(text: str, updated_at: str = "", idx_from_end: int = 0, uses: int = 0) -> float:
            text_tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
            overlap = len(query_tokens & text_tokens) if query_tokens else 0
            recency_bonus = max(0.0, 2.0 - idx_from_end * 0.1)
            use_bonus = min(1.5, float(uses) * 0.25)
            return overlap * 5.0 + recency_bonus + use_bonus

        prefs = store["preferences"]
        if prefs:
            scored_prefs: list[tuple[float, str, str]] = []
            items = list(prefs.items())
            total = len(items)
            for idx, (k, v) in enumerate(items):
                val = v.get("value", v) if isinstance(v, dict) else v
                uses = int(v.get("uses", 0)) if isinstance(v, dict) else 0
                updated = str(v.get("updated_at", "")) if isinstance(v, dict) else ""
                line = f"- {k}: {val}"
                sc = _score_entry(line, updated, total - 1 - idx, uses)
                scored_prefs.append((sc, k, line))
            scored_prefs.sort(key=lambda item: item[0], reverse=True)
            chosen_lines: list[str] = []
            for _, k, line in scored_prefs:
                if chosen_lines and used_chars + len(line) + 1 > int(char_budget * 0.55):
                    break
                chosen_lines.append(line)
                used_chars += len(line) + 1
                if query_tokens and isinstance(prefs.get(k), dict):
                    prefs[k]["uses"] = int(prefs[k].get("uses", 0)) + 1
            if chosen_lines:
                sections.append("Saved user preferences & facts:\n" + "\n".join(chosen_lines))

        events = store["life_events"]
        if events:
            recent_events = events[-25:]
            total_ev = len(recent_events)
            scored_ev: list[tuple[float, str]] = []
            for idx, ev in enumerate(recent_events):
                line = f"- [{ev.get('timestamp', '')}] ({ev.get('category', 'life')}) {ev.get('summary', '')}"
                sc = _score_entry(line, str(ev.get("timestamp", "")), total_ev - 1 - idx, int(ev.get("uses", 0)))
                scored_ev.append((sc, line))
            scored_ev.sort(key=lambda item: item[0], reverse=True)
            chosen_ev: list[str] = []
            for _, line in scored_ev:
                if chosen_ev and used_chars + len(line) + 1 > int(char_budget * 0.85):
                    break
                chosen_ev.append(line)
                used_chars += len(line) + 1
            if chosen_ev:
                sections.append("What is currently happening in the user's life:\n" + "\n".join(chosen_ev))

        notes = store["session_notes"][-8:]
        if notes:
            chosen_notes: list[str] = []
            for n in reversed(notes):
                line = f"- [{n.get('timestamp', '')}] User: {n.get('user', '')} -> JARVIS: {n.get('jarvis', '')}"
                if chosen_notes and used_chars + len(line) + 1 > char_budget:
                    break
                chosen_notes.append(line)
                used_chars += len(line) + 1
            if chosen_notes:
                chosen_notes.reverse()
                sections.append("Recent conversation continuity (across restarts):\n" + "\n".join(chosen_notes))

        return "\n\n".join(sections)
