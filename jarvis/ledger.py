"""Append-only daily JSONL action ledger for JARVIS auditing & debugging."""

from __future__ import annotations

import datetime
import json
import re
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

_SECRET_PATTERNS = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|AIza[A-Za-z0-9_\-]{20,}|nvapi-[A-Za-z0-9_\-]{16,}|AQ\.[A-Za-z0-9_\-]{16,})\b"),
)


def sanitize_ledger_text(text: str) -> str:
    """Redact common API-key/token formats before writing audit ledger entries."""
    out = text or ""
    out = _SECRET_PATTERNS[0].sub(r"\1[REDACTED]", out)
    out = _SECRET_PATTERNS[1].sub("[REDACTED_KEY]", out)
    return out

# Rough per-1M-token rates (USD) for optional API-key cost estimates; subscription/local routes are 0.
_MODEL_RATES_USD_PER_M: dict[str, tuple[float, float]] = {
    "gemini-4-live": (0.75, 3.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-flash": (0.30, 2.50),
    "openai_compat": (0.0, 0.0),
    "antigravity": (0.0, 0.0),
    "ollama": (0.0, 0.0),
    "reflex": (0.0, 0.0),
    "stop_word": (0.0, 0.0),
}
USD_TO_INR = 86.0


def estimate_tokens(text: str) -> int:
    """Estimate token count cheaply when a provider doesn't return exact usage metadata."""
    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 3) // 4)


def estimate_cost_usd(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Return rough incremental USD cost estimate for a turn."""
    prov = (provider or "").strip().lower()
    mod = (model or "").strip().lower()
    rate = _MODEL_RATES_USD_PER_M.get(mod) or _MODEL_RATES_USD_PER_M.get(prov)
    if rate is None:
        for key, pair in _MODEL_RATES_USD_PER_M.items():
            if key in mod:
                rate = pair
                break
    if rate is None:
        return 0.0
    in_rate, out_rate = rate
    return round((max(0, input_tokens) * in_rate + max(0, output_tokens) * out_rate) / 1_000_000.0, 6)


class DailyLedger:
    """Writes structured per-day `.jsonl` rows under ~/.jarvis/ledger/YYYY-MM-DD.jsonl."""

    def __init__(
        self,
        ledger_dir: Path,
        enabled: bool = True,
        retention_days: int = 30,
    ) -> None:
        self.ledger_dir = Path(ledger_dir)
        self.enabled = bool(enabled)
        self.retention_days = max(1, int(retention_days))
        self._lock = threading.Lock()
        self._pruned_on_day: str = ""

    def today_file(self) -> Path:
        return self.ledger_dir / f"{time.strftime('%Y-%m-%d')}.jsonl"

    def prune_old_ledgers(self) -> int:
        """Delete daily `.jsonl` files older than `retention_days` to bound disk usage."""
        if not self.ledger_dir.exists():
            return 0
        cutoff = datetime.date.today() - datetime.timedelta(days=self.retention_days)
        removed = 0
        for p in self.ledger_dir.glob("*.jsonl"):
            try:
                day = datetime.date.fromisoformat(p.stem)
                if day < cutoff:
                    p.unlink(missing_ok=True)
                    removed += 1
            except (ValueError, OSError):
                continue
        return removed

    def append(self, row: dict[str, Any]) -> None:
        if not self.enabled:
            return
        today_str = time.strftime("%Y-%m-%d")
        sanitized: dict[str, Any] = {}
        for k, v in row.items():
            sanitized[k] = sanitize_ledger_text(v) if isinstance(v, str) else v
        payload = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "ts": round(time.time(), 3),
            **sanitized,
        }
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._lock:
            self.ledger_dir.mkdir(parents=True, exist_ok=True)
            if self._pruned_on_day != today_str:
                self._pruned_on_day = today_str
                self.prune_old_ledgers()
            with self.today_file().open("a", encoding="utf-8") as fh:
                fh.write(line)

    def record_tool_call(
        self,
        tool: str,
        lane: str,
        duration_ms: float,
        ok: bool,
        aborted: bool = False,
        error: str = "",
    ) -> None:
        entry: dict[str, Any] = {
            "type": "tool",
            "tool": tool,
            "lane": lane,
            "duration_ms": round(duration_ms, 1),
            "ok": ok,
        }
        if aborted:
            entry["aborted"] = True
        if error:
            entry["error"] = error[:180]
        self.append(entry)

    def record_reflex(
        self,
        action: str,
        tool: str,
        duration_ms: float,
        ok: bool,
        note: str = "",
    ) -> None:
        entry: dict[str, Any] = {
            "type": "reflex",
            "action": action,
            "tool": tool,
            "duration_ms": round(duration_ms, 1),
            "ok": ok,
        }
        if note:
            entry["note"] = note[:160]
        self.append(entry)

    def record_turn(
        self,
        source: str,
        user_text: str,
        reply_text: str,
        duration_ms: float,
        via: str = "llm",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float | None = None,
        model: str = "",
    ) -> None:
        in_tok = int(input_tokens) if input_tokens > 0 else (0 if via in ("reflex", "stop_word") else estimate_tokens(user_text))
        out_tok = int(output_tokens) if output_tokens > 0 else (0 if via in ("reflex", "stop_word") else estimate_tokens(reply_text))
        resolved_cost = (
            round(float(cost_usd), 6)
            if cost_usd is not None
            else estimate_cost_usd(via, model, in_tok, out_tok)
        )
        entry: dict[str, Any] = {
            "type": "turn",
            "source": source,
            "via": via,
            "duration_ms": round(duration_ms, 1),
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "cost_usd": resolved_cost,
            "user": " ".join(user_text.split())[:160],
            "reply": " ".join(reply_text.split())[:180],
        }
        if model:
            entry["model"] = model
        self.append(entry)

    def read_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        path = self.today_file()
        if not path.exists():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        items: list[dict[str, Any]] = []
        for raw in lines[-max(1, limit) :]:
            try:
                items.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
        return items

    def summary(self, days: int = 7) -> dict[str, Any]:
        """Aggregate turns, reflex hits, tokens, estimated cost, and top tools over recent days."""
        n_days = max(1, min(30, int(days)))
        today = datetime.date.today()
        daily: list[dict[str, Any]] = []
        tool_counts: Counter[str] = Counter()
        total_turns = 0
        total_reflexes = 0
        total_tokens = 0
        total_cost_usd = 0.0

        for offset in range(n_days - 1, -1, -1):
            day_str = (today - datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
            day_file = self.ledger_dir / f"{day_str}.jsonl"
            d_turns = 0
            d_reflexes = 0
            d_tokens = 0
            d_cost = 0.0
            if day_file.exists():
                try:
                    raw_lines = day_file.read_text(encoding="utf-8").splitlines()
                except OSError:
                    raw_lines = []
                for line in raw_lines:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    rtype = row.get("type")
                    if rtype == "turn":
                        d_turns += 1
                        if row.get("via") == "reflex":
                            d_reflexes += 1
                        d_tokens += int(row.get("total_tokens", 0) or 0)
                        d_cost += float(row.get("cost_usd", 0.0) or 0.0)
                    elif rtype == "tool":
                        tname = str(row.get("tool", "")).strip()
                        if tname:
                            tool_counts[tname] += 1
            total_turns += d_turns
            total_reflexes += d_reflexes
            total_tokens += d_tokens
            total_cost_usd += d_cost
            daily.append(
                {
                    "date": day_str,
                    "turns": d_turns,
                    "reflexes": d_reflexes,
                    "tokens": d_tokens,
                    "cost_usd": round(d_cost, 6),
                }
            )

        return {
            "days": n_days,
            "total_turns": total_turns,
            "total_reflexes": total_reflexes,
            "total_llm_turns": max(0, total_turns - total_reflexes),
            "total_tokens": total_tokens,
            "total_cost_usd": round(total_cost_usd, 6),
            "total_cost_inr": round(total_cost_usd * USD_TO_INR, 2),
            "daily": daily,
            "top_tools": tool_counts.most_common(5),
        }

    def format_summary(self, days: int = 7) -> str:
        """Human-readable 7-day activity & token/cost chart for the JARVIS menu dialog."""
        stats = self.summary(days=days)
        lines = [
            f"Last {stats['days']} days: {stats['total_turns']} turns "
            f"({stats['total_reflexes']} instant reflexes, {stats['total_llm_turns']} LLM)",
            f"Est. tokens: {stats['total_tokens']:,}  |  "
            f"Est. incremental API cost: ${stats['total_cost_usd']:.4f} (≈ ₹{stats['total_cost_inr']:.2f})",
            "",
        ]
        max_turns = max((d["turns"] for d in stats["daily"]), default=1) or 1
        for d in stats["daily"]:
            bar_len = int(round((d["turns"] / max_turns) * 10)) if d["turns"] > 0 else 0
            bar = "█" * bar_len + "·" * (10 - bar_len)
            lines.append(f"{d['date'][5:]}  {bar}  {d['turns']:>2} turns  ({d['tokens']:,} tok)")
        if stats["top_tools"]:
            top = ", ".join(f"{name} ({cnt})" for name, cnt in stats["top_tools"])
            lines.extend(["", f"Top tools: {top}"])
        return "\n".join(lines)
