"""Persistent subprocess worker running inside Caramel-2's MLX virtualenv."""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from pathlib import Path


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Caramel-2 persistent streaming TTS worker")
    parser.add_argument("--caramel-dir", required=True, help="Path to caramel-2 repository")
    parser.add_argument("--weights-dir", default="", help="Path to Caramel-2 weights directory")
    parser.add_argument("--memory-limit-gb", type=float, default=4.0)
    args = parser.parse_args(argv)

    caramel_dir = Path(args.caramel_dir).expanduser().resolve()
    weights_dir = (
        Path(args.weights_dir).expanduser().resolve()
        if args.weights_dir
        else (caramel_dir / "weights")
    )
    if str(caramel_dir) not in sys.path:
        sys.path.insert(0, str(caramel_dir))

    import caramel
    import mlx.core as mx
    import numpy as np

    engine = caramel.CaramelEngine(weights_dir=weights_dir)
    limit_bytes = int(max(2.5, float(args.memory_limit_gb)) * (1024**3))
    mx.set_memory_limit(limit_bytes)
    mx.set_cache_limit(128 * 1024**2)

    _emit(
        {
            "event": "ready",
            "voices": list(engine.voices.keys()),
            "styles": list(caramel.STYLES.keys()),
            "sample_rate": int(caramel.SAMPLE_RATE),
        }
    )

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            _emit({"event": "error", "error": f"Invalid JSON: {exc}"})
            continue

        req_id = req.get("id")
        cmd = str(req.get("cmd", "stream")).strip().lower()
        if cmd == "ping":
            _emit({"id": req_id, "event": "pong"})
            continue
        if cmd == "shutdown":
            _emit({"id": req_id, "event": "bye"})
            break

        text = str(req.get("text", "")).strip()
        if not text:
            _emit({"id": req_id, "event": "error", "error": "text is required"})
            continue

        voice = str(req.get("voice") or "caramel-2-male")
        style = str(req.get("style") or "normal")
        seed = int(req.get("seed", 697))
        steps = max(4, min(20, int(req.get("steps", 7))))
        schedule = str(req.get("schedule") or "cosine125_180")

        t0 = time.perf_counter()
        try:
            if cmd == "generate":
                best_of = max(1, min(4, int(req.get("best_of", 1))))
                out_raw = str(req.get("output") or "").strip()
                out_path = Path(out_raw).expanduser() if out_raw else None
                wav_path, dur, elapsed = engine.generate(
                    text,
                    voice=voice,
                    seed=seed,
                    steps=max(6, steps),
                    style=style,
                    schedule=schedule,
                    output=out_path,
                    best_of=best_of,
                )
                mx.clear_cache()
                _emit(
                    {
                        "id": req_id,
                        "event": "done",
                        "path": str(wav_path),
                        "duration": round(float(dur), 3),
                        "elapsed": round(float(elapsed), 3),
                    }
                )
                continue

            # Streaming synthesis supporting any tone/style via _patches(...) + vocoder.
            state = {}
            pending = []
            total_samples = 0
            for patch in engine._patches(text, voice, seed, steps, style, schedule):
                pending.append(patch)
                if len(pending) == 2:
                    audio = engine.vocoder.decode(mx.concatenate(pending, axis=1), state)
                    pending.clear()
                    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
                    if arr.size > 0:
                        total_samples += int(arr.size)
                        _emit(
                            {
                                "id": req_id,
                                "event": "chunk",
                                "sr": int(caramel.SAMPLE_RATE),
                                "b64": base64.b64encode(arr.tobytes()).decode("ascii"),
                            }
                        )
            if pending:
                audio = engine.vocoder.decode(pending[0], state)
                arr = np.asarray(audio, dtype=np.float32).reshape(-1)
                if arr.size > 0:
                    total_samples += int(arr.size)
                    _emit(
                        {
                            "id": req_id,
                            "event": "chunk",
                            "sr": int(caramel.SAMPLE_RATE),
                            "b64": base64.b64encode(arr.tobytes()).decode("ascii"),
                        }
                    )
            mx.clear_cache()
            elapsed = time.perf_counter() - t0
            _emit(
                {
                    "id": req_id,
                    "event": "done",
                    "duration": round(total_samples / float(caramel.SAMPLE_RATE), 3),
                    "elapsed": round(float(elapsed), 3),
                }
            )
        except Exception as exc:
            _emit({"id": req_id, "event": "error", "error": str(exc)})

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
