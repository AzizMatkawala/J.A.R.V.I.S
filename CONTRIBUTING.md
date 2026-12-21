# Contributing to J.A.R.V.I.S.

Thank you for helping improve J.A.R.V.I.S.!

## Local Development

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q
```

## Guidelines
- Keep platform-specific imports (`AppKit`, `Quartz`, `ScreenCaptureKit`, `win32gui`, `mss`, `uiautomation`) **lazy** inside functions so both macOS and Windows stay clean and importable.
- Never commit personal paths, API keys, `config.json`, `token.json`, `credentials.json`, or `memory.json`.
- Any new tool added to `TOOL_SCHEMAS` in `jarvis/tools.py` automatically syncs to CLI structured-output schemas via `build_jarvis_schema_json()` and should be classified in `jarvis/lanes.py` (`screen` vs `background`).
- Add focused unit tests in `tests/` and verify `pytest -q` passes with zero failures before opening a pull request.
