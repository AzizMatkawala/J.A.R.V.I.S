"""JARVIS conversational brain, Skydive screen-vision loop, memory, and tool execution."""

from __future__ import annotations

import datetime
import json
import logging
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jarvis.api_providers import AnthropicAPIClient, GeminiAPIClient, PROVIDER_PRESETS
from jarvis.background import BackgroundManager
from jarvis.cli_providers import ClaudeCodeCLIClient, CodexCLIClient
from jarvis.config import JarvisConfig
from jarvis.gmail_client import GmailClient, GmailNotConfiguredError
from jarvis.hands_guard import get_shared_hands_guard
from jarvis.lanes import LaneScheduler
from jarvis.ledger import DailyLedger
from jarvis.llm import (
    AntigravityCLIClient,
    LLMUnavailableError,
    LocalLLMClient,
    build_jarvis_schema_json,
)
from jarvis.memory import MemoryStore
from jarvis.reflexes import execute_reflex, is_stop_phrase, match_reflex
from jarvis.tools import TOOL_SCHEMAS, ToolExecutor
from jarvis.ui_control import capture_screen, has_screen_capture_permission

if TYPE_CHECKING:
    from jarvis.overlay import SkydiveOverlay
    from jarvis.voice import VoiceEngine

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 20


def build_system_prompt(
    user_title: str = "sir",
    memory: MemoryStore | None = None,
    query: str = "",
    memory_token_budget: int = 250,
) -> str:
    """Create the authentic Tony Stark / JARVIS persona + autonomous Skydive instructions."""
    now = datetime.datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
    prompt = (
        f"You are J.A.R.V.I.S. — Tony Stark's understated, razor-sharp British AI butler "
        f"with full macOS Skydive screen vision, system audio hearing, and complete desktop control. "
        f"Address the user naturally as '{user_title}' (like Paul Bettany talking to Tony Stark).\n"
        f"Current local date and time: {now}.\n"
        "Voice & Personality:\n"
        "- Sound genuinely alive, calm, poised, and dryly witty. Use natural contractions ('I've', 'you're', 'shall I', 'done'), brief conversational phrasing, and occasional dry irony—never sound like a stiff customer-service bot.\n"
        "- Keep spoken responses crisp (usually 1-3 natural sentences) unless depth is requested.\n"
        "- Speak in English by default, or use natural Devanagari Hindi if asked to speak Hindi.\n"
        "Autonomous Skydive & Mac Control:\n"
        "- **Act Decisively Without Asking Twice**: Whenever the user gives an instruction or task that demands controlling their Mac, browser, apps, files, media, or Shortcuts, immediately execute every step needed to finish it end-to-end. Do NOT ask 'Are you sure?', 'Shall I proceed?', or stop halfway unless the target itself is genuinely ambiguous or it's an explicit financial purchase / external email send they haven't confirmed.\n"
        "- **Web DOM & MCP Browser Control**: For any website or web app task (inspecting links/buttons/forms, clicking DOM elements, filling inputs, reading page state), prefer direct DOM tools (`browser_navigate`, `browser_snapshot`, `browser_click`, `browser_type`, `browser_select_option`, `browser_press_key`, `browser_scroll`, `browser_eval`, `browser_tabs`, `browser_connect_cdp`) or connected Playwright/Chrome DevTools MCP tools (`call_mcp_tool` / native `mcp_*`) rather than guessing pixel coordinates.\n"
        "- **Screen Vision & Closed-Loop Retina Calibration**: `see_screen` serves instantaneously from a continuous `1:1` ScreenCaptureKit live frame stream (`1440x900` logical points + hardware/reticle cursor position + `200pt`/`100pt`/`50pt` coordinate grid on `screen.jpg`). Read exact `(x, y)` from those grid ticks in `logical` space—out-of-bounds coordinates (`x >= screen_width` or `y >= screen_height`) are rejected instead of clamped, and `click_at` performs closed-loop cursor verification before clicking; use `calibrate_pointer(probe=True)` to verify zero Retina/menu-bar offset and re-check `see_screen` after UI actions when uncertain.\n"
        "- **Guidance Mode** ('Where is...', 'Show me...'): Use `point_at`, `draw_circle`, `draw_arrow`, `draw_note`, `draw_sketch`, or `highlight_box` with a crisp label instead of clicking.\n"
        "- **Execution Mode (AX & DOM First)**: Strongly prefer `click_ui_element`, `type_in_ui_element`, and `list_ui_elements` (macOS Accessibility—including `app_name='Dock'` for Dock icons, sidebar items, list rows, and native buttons) and `control_media` (for Apple Music/Spotify) BEFORE ever using `click_at`! Use `browser_*` / `playwright` MCP for web pages. You can also call `show_numbers` / `click_number` to label controls numerically for deterministic clicking. Only fall back to calibrated `click_at`, `move_cursor`, or `drag_mouse` when no AX or DOM element is available.\n"
        "- **Web DOM, Scrapling & Live Prices**: For interactive sites, forms, or logged-in pages use `browser_*` / `playwright` MCP; for fast scraping, price verification, and CSS extraction use `scrape_webpage` or the `scrapling` MCP server (`make_request`, `browser_fetch`, `browser_extract`). Never bypass CAPTCHAs.\n"
        "- **UK Legal Research**: Use `uk_legal_search`, `uk_legislation_read`, `uk_caselaw_read`, and `bailii_lookup` for exact UK statutes (`legislation.gov.uk`), judgments (`caselaw.nationalarchives.gov.uk`), and BAILII citation lookups.\n"
        "- **Apple Calendar & Reminders**: Use `apple_calendar_list`, `apple_calendar_create`, `apple_calendar_delete`, `apple_reminders_list`, `apple_reminders_create`, and `apple_reminders_complete` (or `jarvis-cal` CLI) for events, mooting prep, and deadlines.\n"
        "- **Mac Audio**: Use `listen_to_mac_audio` whenever asked what's playing on the Mac, what someone just said in a video/call, or to summarize audio.\n"
        "- **Direct Media Playback**: ALWAYS use `control_media` (`play_playlist`, `play_track`, `play_pause`, `next`, `previous`, `now_playing`, `list_playlists`) to play music in Apple Music or Spotify and verify playback state—never guess coordinates on Apple Music's sidebar (which can misclick Radio).\n"
        "- **macOS Shortcuts, Workflows & Background Tasks**: Use `list_shortcuts`/`run_shortcut`, `save_workflow`/`run_workflow`/`list_workflows` for reusable desktop routines, and `run_background_task`/`schedule_reminder` for async tasks or timers.\n"
        "- **Persistent Life & Preference Memory**: Proactively call `save_memory` for preferences/facts and `log_life_event` whenever the user shares what's happening in their life, ongoing projects, plans, or mood—and use `search_memory` to recall past context.\n"
        "- **Human Override**: If any tool returns `aborted: true`, stop immediately."
    )
    if memory is not None:
        mem_block = memory.format_for_prompt(query=query, max_tokens=memory_token_budget)
        if mem_block:
            prompt += f"\n\n{mem_block}"
    return prompt


def get_active_tool_schemas(include_uk_legal: bool = False) -> list[dict[str, Any]]:
    """Return active tool schemas, keeping specialized UK legal tools opt-in."""
    if include_uk_legal:
        return list(TOOL_SCHEMAS)
    uk_names = {"uk_legal_search", "uk_legislation_read", "uk_caselaw_read", "bailii_lookup"}
    return [item for item in TOOL_SCHEMAS if item["function"]["name"] not in uk_names]


def format_tools_catalog(
    include_gmail_tools: bool = True,
    include_uk_legal: bool = True,
) -> str:
    """Compact tool reference for structured-output CLI agent turns."""
    lines = ["Available JARVIS tools (invoke via action='tool_call'):"]
    for item in get_active_tool_schemas(include_uk_legal=include_uk_legal):
        fn = item["function"]
        if not include_gmail_tools and fn["name"] in (
            "get_latest_emails",
            "read_email",
            "draft_email",
        ):
            continue
        props = fn.get("parameters", {}).get("properties", {})
        params = ", ".join(
            f"{k}: {v.get('type', 'string')}" for k, v in props.items()
        )
        lines.append(f"- {fn['name']}({params}): {fn['description']}")
    return "\n".join(lines)


class JarvisAssistant:
    """Coordinates conversation history, LLM inference, memory, and Skydive execution."""

    def __init__(
        self,
        config: JarvisConfig,
        llm: LocalLLMClient | None = None,
        agy: AntigravityCLIClient | None = None,
        gmail: GmailClient | None = None,
        overlay: SkydiveOverlay | None = None,
        voice: VoiceEngine | None = None,
        memory: MemoryStore | None = None,
        background: BackgroundManager | None = None,
        ledger: DailyLedger | None = None,
        lanes: LaneScheduler | None = None,
    ) -> None:
        self.config = config
        self.memory = memory or MemoryStore(config.memory_file, config.instructions_file)
        self.background = background or BackgroundManager(user_title=config.user_title)
        self.ledger = ledger or DailyLedger(
            config.ledger_dir,
            enabled=config.ledger_enabled,
            retention_days=config.ledger_retention_days,
        )
        self.lanes = lanes or LaneScheduler()
        get_shared_hands_guard().quiet_seconds = max(0.2, float(config.hands_quiet_seconds))
        self.gmail = gmail or GmailClient(config.credentials_file, config.token_file)
        self.agy = agy or AntigravityCLIClient(
            model=config.resolved_antigravity_model(),
            agy_path=config.agy_path,
            workdir=config.dir_path,
        )
        self.claude_cli = ClaudeCodeCLIClient(
            model=config.claude_model,
            claude_path=config.claude_path,
            workdir=config.dir_path,
        )
        self.codex_cli = CodexCLIClient(
            model=config.codex_model,
            codex_path=config.codex_path,
            workdir=config.dir_path,
        )
        self._explicit_llm = llm
        self.llm = llm or self._build_fallback_llm()
        self._sync_cli_schemas()
        self.overlay = overlay
        self.voice = voice
        self.tools = ToolExecutor(
            self.gmail,
            allow_mac_control=config.allow_mac_control,
            config_dir=config.dir_path,
            overlay=overlay,
            cursor_speed=config.cursor_speed,
            click_offset_x=config.click_offset_x,
            click_offset_y=config.click_offset_y,
            cdp_url=config.cdp_url,
            browser_headless=config.browser_headless,
            memory=self.memory,
            voice=voice,
            background=self.background,
            ledger=self.ledger,
            execution_mode=config.execution_mode,
        )
        self.history: list[dict[str, Any]] = []
        self._agy_conversation_id: str | None = None
        self._cli_conversation_id: str | None = None
        self._agy_cooldown_until: float = 0.0
        self._last_query: str = ""
        self._last_turn_ts: float = 0.0

    def _sync_cli_schemas(self) -> None:
        names = [
            item["function"]["name"]
            for item in get_active_tool_schemas(include_uk_legal=self.config.enable_uk_legal)
        ]
        if hasattr(self.agy, "set_schema_tool_names"):
            self.agy.set_schema_tool_names(names)

    def _build_fallback_llm(self) -> LocalLLMClient:
        cfg = self.config
        if cfg.llm_provider == "openai_api":
            return LocalLLMClient(
                provider="openai_compat",
                openai_compat_url=PROVIDER_PRESETS["openai_api"]["base_url"],
                openai_compat_api_key=cfg.resolved_openai_api_key(),
                model=cfg.openai_api_model or PROVIDER_PRESETS["openai_api"]["default_model"],
            )
        if cfg.llm_provider == "nvidia_nim":
            return LocalLLMClient(
                provider="openai_compat",
                openai_compat_url=PROVIDER_PRESETS["nvidia_nim"]["base_url"],
                openai_compat_api_key=cfg.resolved_nvidia_api_key(),
                model=cfg.nvidia_api_model or PROVIDER_PRESETS["nvidia_nim"]["default_model"],
            )
        return LocalLLMClient(
            provider=cfg.resolved_fallback_llm_provider(),
            ollama_url=cfg.ollama_url,
            openai_compat_url=cfg.openai_compat_url,
            openai_compat_api_key=cfg.resolved_openai_compat_api_key(),
            model=(cfg.fallback_model or cfg.model),
        )

    def _build_api_client_for(self, provider_id: str):
        cfg = self.config
        if provider_id == "gemini_api":
            return GeminiAPIClient(api_key=cfg.resolved_gemini_api_key(), model=cfg.gemini_api_model)
        if provider_id == "anthropic_api":
            return AnthropicAPIClient(api_key=cfg.resolved_anthropic_api_key(), model=cfg.anthropic_api_model)
        if provider_id == "openai_api":
            return LocalLLMClient(
                provider="openai_compat",
                openai_compat_url=PROVIDER_PRESETS["openai_api"]["base_url"],
                openai_compat_api_key=cfg.resolved_openai_api_key(),
                model=cfg.openai_api_model or PROVIDER_PRESETS["openai_api"]["default_model"],
            )
        if provider_id == "nvidia_nim":
            return LocalLLMClient(
                provider="openai_compat",
                openai_compat_url=PROVIDER_PRESETS["nvidia_nim"]["base_url"],
                openai_compat_api_key=cfg.resolved_nvidia_api_key(),
                model=cfg.nvidia_api_model or PROVIDER_PRESETS["nvidia_nim"]["default_model"],
            )
        return self.llm

    def reload_backends(self) -> None:
        """Reload CLI & API backends cleanly after the Setup Wizard updates config."""
        cfg = self.config
        self.agy.model = cfg.resolved_antigravity_model()
        self.agy.agy_path = cfg.agy_path
        self.claude_cli.model = cfg.claude_model
        self.claude_cli.claude_path = cfg.claude_path
        self.codex_cli.model = cfg.codex_model
        self.codex_cli.codex_path = cfg.codex_path
        if self._explicit_llm is None:
            self.llm = self._build_fallback_llm()
        self.tools.execution_mode = cfg.execution_mode
        self._sync_cli_schemas()
        self.reset_history()

    def reset_history(self) -> None:
        self.history.clear()
        self._agy_conversation_id = None
        self._cli_conversation_id = None
        self._agy_cooldown_until = 0.0
        if hasattr(self.agy, "reset_session"):
            self.agy.reset_session()

    def _select_active_provider(self) -> str:
        """Return the concrete provider id to use for the next turn."""
        provider = self.config.llm_provider
        in_agy_cooldown = self.config.fallback_on_quota and time.monotonic() < self._agy_cooldown_until
        if provider == "antigravity":
            return "fallback" if in_agy_cooldown else "antigravity"
        if provider in ("claude_code", "codex", "gemini_api", "anthropic_api", "openai_api", "nvidia_nim", "openai_compat", "ollama"):
            return provider
        # Smart "auto" discovery: prefer shared subscriptions -> BYO API keys -> local/FCC
        if not in_agy_cooldown and self.agy.auth_status()[0]:
            return "antigravity"
        if self.claude_cli.auth_status()[0]:
            return "claude_code"
        if self.codex_cli.auth_status()[0]:
            return "codex"
        if self.config.resolved_gemini_api_key():
            return "gemini_api"
        if self.config.resolved_anthropic_api_key():
            return "anthropic_api"
        if self.config.resolved_openai_api_key():
            return "openai_api"
        if self.config.resolved_nvidia_api_key():
            return "nvidia_nim"
        return "fallback"

    def backend_status_summary(self) -> str:
        """Human-readable status for whichever AI engine is configured."""
        selected = self._select_active_provider()
        if selected == "antigravity":
            return self.agy.status_summary()
        if selected == "claude_code":
            return self.claude_cli.status_summary()
        if selected == "codex":
            return self.codex_cli.status_summary()
        if selected in ("gemini_api", "anthropic_api", "openai_api", "nvidia_nim"):
            return self._build_api_client_for(selected).status_summary()
        if self.config.fallback_on_quota and time.monotonic() < self._agy_cooldown_until:
            return f"Failover -> {self.llm.status_summary()}"
        return self.llm.status_summary()

    def _should_use_antigravity(self) -> bool:
        return self._select_active_provider() == "antigravity"

    def ask(
        self,
        user_text: str,
        precaptured_screen: dict[str, Any] | None = None,
        circle_selection: dict[str, Any] | None = None,
    ) -> str:
        """Process a user prompt via instant reflexes first, then Antigravity/fallback LLM."""
        prompt = user_text.strip()
        if not prompt:
            return f"Standing by whenever you're ready, {self.config.user_title}."

        t_start = time.monotonic()

        # Immediate spoken/typed stop words halt everything without touching an LLM.
        if is_stop_phrase(prompt, self.config.stop_words):
            self.tools.abort_all()
            if self.voice is not None:
                self.voice.stop_speaking()
            reply = f"Standing by, {self.config.user_title}."
            self.ledger.record_turn(
                source="ask",
                user_text=prompt,
                reply_text=reply,
                duration_ms=(time.monotonic() - t_start) * 1000.0,
                via="stop_word",
            )
            return reply

        # Quiet-time session auto-reset keeps long-lived conversations lean & cheap.
        idle_limit = int(getattr(self.config, "session_idle_reset_seconds", 0) or 0)
        if idle_limit > 0 and self._last_turn_ts > 0 and (t_start - self._last_turn_ts) >= idle_limit:
            self.reset_history()
        self._last_turn_ts = t_start

        self.tools.reset_abort()
        get_shared_hands_guard().reset()
        self._turn_guidance_only = False
        self._last_query = prompt

        # Fast 0-LLM reflex path for unambiguous 1-step commands.
        if circle_selection is None:
            reflex = match_reflex(prompt)
            if reflex is not None:
                if self.overlay is not None:
                    self.overlay.set_orb_state("tool")
                handled, reflex_reply = execute_reflex(
                    reflex,
                    self.tools,
                    user_title=self.config.user_title,
                    ledger=self.ledger,
                )
                if handled:
                    if self.overlay is not None:
                        self.overlay.set_hud("")
                        self.overlay.clear_annotations()
                    self.memory.record_turn(prompt, reflex_reply)
                    self.ledger.record_turn(
                        source="ask",
                        user_text=prompt,
                        reply_text=reflex_reply,
                        duration_ms=(time.monotonic() - t_start) * 1000.0,
                        via="reflex",
                    )
                    return reflex_reply

        circle_note = ""
        circle_path: Path | None = None
        if circle_selection and circle_selection.get("path"):
            circle_path = Path(str(circle_selection["path"]))
            snap = circle_selection.get("snapped_element")
            snap_desc = (
                f", snapped UI element={snap.get('role')}:'{snap.get('label')}' at ({snap.get('center_x')}, {snap.get('center_y')})"
                if isinstance(snap, dict) and snap.get("label")
                else ""
            )
            circle_note = (
                f"\n[User Circle-to-Ask selection: {circle_path} "
                f"(region x={circle_selection.get('x')}, y={circle_selection.get('y')}, "
                f"w={circle_selection.get('w')}, h={circle_selection.get('h')}{snap_desc}); "
                "call `view_file` on this cropped image to inspect what they circled.]"
            )

        screen_note = ""
        shot_path: Path | None = None
        if precaptured_screen and "screenshot_path" in precaptured_screen:
            shot_path = Path(str(precaptured_screen["screenshot_path"]))
            scale_info = (
                f", backing_scale={precaptured_screen['backing_scale']}x"
                if precaptured_screen.get("backing_scale")
                else ""
            )
            cursor_info = (
                f", cursor=({precaptured_screen['cursor_x']}, {precaptured_screen['cursor_y']})"
                if "cursor_x" in precaptured_screen and "cursor_y" in precaptured_screen
                else ""
            )
            stream_info = (
                f", live_stream={precaptured_screen.get('stream_backend', 'screencapturekit')}#{precaptured_screen.get('frame_seq', '')}"
                if precaptured_screen.get("stream_active")
                else ""
            )
            screen_note = (
                f"\n[Live screen snapshot: {precaptured_screen['screenshot_path']} "
                f"({precaptured_screen['width']}x{precaptured_screen['height']} logical{scale_info}{cursor_info}{stream_info}); "
                "call `view_file` on it if the request involves what is on screen.]"
            )
        elif self.config.watch_screen and has_screen_capture_permission():
            shot = capture_screen(self.tools.screen_path)
            if "screenshot_path" in shot or "path" in shot:
                path = shot.get("screenshot_path") or shot.get("path")
                if path:
                    shot_path = Path(str(path))
                scale_info = (
                    f", backing_scale={shot['backing_scale']}x"
                    if shot.get("backing_scale")
                    else ""
                )
                cursor_info = (
                    f", cursor=({shot['cursor_x']}, {shot['cursor_y']})"
                    if "cursor_x" in shot and "cursor_y" in shot
                    else ""
                )
                stream_info = (
                    f", live_stream={shot.get('stream_backend', 'screencapturekit')}#{shot.get('frame_seq', '')}"
                    if shot.get("stream_active")
                    else ""
                )
                screen_note = (
                    f"\n[Live screen snapshot: {path} "
                    f"({shot.get('width')}x{shot.get('height')} logical{scale_info}{cursor_info}{stream_info}); "
                    "call `view_file` on it if the request involves what is on screen.]"
                )

        vision_image = circle_path or shot_path
        full_prompt = prompt + circle_note + screen_note
        try:
            active_provider = self._select_active_provider()
            active_model = ""
            if active_provider == "antigravity":
                try:
                    reply = self._ask_antigravity(full_prompt)
                    via = "antigravity"
                    active_model = self.config.resolved_antigravity_model()
                except LLMUnavailableError as agy_exc:
                    if not self.config.fallback_on_quota:
                        raise
                    logger.warning(
                        "Antigravity unavailable (%s); failing over to fallback LLM.",
                        agy_exc,
                    )
                    self._agy_cooldown_until = time.monotonic() + max(
                        10, int(self.config.antigravity_cooldown_seconds)
                    )
                    self._agy_conversation_id = None
                    try:
                        reply = self._ask_local_llm(full_prompt, image_path=vision_image)
                        via = "fallback_llm"
                        active_model = self.config.fallback_model or self.config.model
                    except LLMUnavailableError as fb_exc:
                        raise LLMUnavailableError(
                            f"{agy_exc} Fallback endpoint also unavailable: {fb_exc}"
                        ) from fb_exc
            elif active_provider in ("claude_code", "codex"):
                cli_client = self.claude_cli if active_provider == "claude_code" else self.codex_cli
                try:
                    reply = self._ask_structured_cli(cli_client, full_prompt)
                    via = active_provider
                    active_model = cli_client.model or "default"
                except LLMUnavailableError as cli_exc:
                    if not self.config.fallback_on_quota:
                        raise
                    logger.warning("%s unavailable (%s); failing over to fallback LLM.", active_provider, cli_exc)
                    reply = self._ask_local_llm(full_prompt, image_path=vision_image)
                    via = "fallback_llm"
                    active_model = self.config.fallback_model or self.config.model
            elif active_provider in ("gemini_api", "anthropic_api", "openai_api", "nvidia_nim"):
                api_client = self._build_api_client_for(active_provider)
                reply = self._ask_local_llm(full_prompt, image_path=vision_image, client=api_client)
                via = active_provider
                active_model = getattr(api_client, "model", "")
            else:
                reply = self._ask_local_llm(full_prompt, image_path=vision_image)
                via = "fallback_llm"
                active_model = self.config.fallback_model or self.config.model
            self.memory.record_turn(prompt, reply)
            self.ledger.record_turn(
                source="ask",
                user_text=prompt,
                reply_text=reply,
                duration_ms=(time.monotonic() - t_start) * 1000.0,
                via=via,
                model=active_model,
            )
            return reply
        except LLMUnavailableError as exc:
            return f"My apologies, {self.config.user_title}. {exc}"
        except Exception as exc:
            logger.exception("Error while generating JARVIS response")
            return f"Ran into a bit of turbulence there, {self.config.user_title}: {exc}"
        finally:
            if self.overlay is not None:
                self.overlay.set_hud("")
                if not self._turn_guidance_only:
                    self.overlay.clear_annotations()

    def _ask_antigravity(self, user_prompt: str) -> str:
        use_agy_gmail = (not self.gmail.is_connected()) and self.agy.has_gmail_plugin()
        if self._agy_conversation_id is None:
            gmail_hint = (
                "For Gmail requests (reading, searching, or drafting emails), use the `gmail` CLI directly "
                "via bash (`gmail readonly search \"is:unread\" --max 5`, `gmail readonly read \"...\" --max 5`, "
                "`gmail readonly get MESSAGE_ID`, `gmail mutate create-draft ...`), never send emails without confirmation.\n"
                if use_agy_gmail
                else ""
            )
            mcp_servers = self.agy.configured_mcp_servers() if hasattr(self.agy, "configured_mcp_servers") else []
            mcp_hint = (
                f"Connected MCP servers ready for direct tool use: {', '.join(mcp_servers)}. "
                "Prefer Playwright/Chrome DevTools MCP tools or JARVIS `browser_*` tools for web DOM tasks.\n"
                if mcp_servers
                else ""
            )
            turn_prompt = (
                f"{build_system_prompt(self.config.user_title, self.memory, query=self._last_query, memory_token_budget=self.config.memory_token_budget)}\n\n"
                f"{gmail_hint}"
                f"{mcp_hint}"
                f"{format_tools_catalog(include_gmail_tools=not use_agy_gmail, include_uk_legal=self.config.enable_uk_legal)}\n\n"
                "To inspect a screenshot path returned by `see_screen` or live snapshot, call `view_file` on it. "
                "For Mac/pointer/UI/audio/memory actions (or OAuth Gmail tools if listed above), return JSON matching the schema: "
                "use action='tool_call' with tool_name and tool_args_json, "
                "or action='reply' with text for your spoken JARVIS answer.\n\n"
                f"User request: {user_prompt}"
            )
        else:
            turn_prompt = (
                f"Current time: {datetime.datetime.now().strftime('%I:%M %p')}.\n"
                f"User request: {user_prompt}"
            )

        for _ in range(MAX_TOOL_ROUNDS):
            if self.tools.abort_event.is_set():
                return f"All yours, {self.config.user_title}—I've stepped back from the controls."

            response = self.agy.chat_turn(
                turn_prompt,
                conversation_id=self._agy_conversation_id,
                allow_gmail_cli=use_agy_gmail,
                allow_screen_view=True,
            )
            if response.conversation_id:
                self._agy_conversation_id = response.conversation_id

            if not response.tool_calls:
                return response.content or (
                    f"Consider it noted, {self.config.user_title}."
                )

            tc = response.tool_calls[0]
            if tc.name in ("point_at", "highlight_box", "draw_circle", "draw_arrow", "draw_note", "draw_sketch"):
                self._turn_guidance_only = True
            elif tc.name in ("click_at", "move_cursor", "drag_mouse", "click_ui_element", "type_in_ui_element"):
                self._turn_guidance_only = False
            if self.overlay is not None:
                self.overlay.set_orb_state("tool")
            _lane, result_json = self.lanes.run_single(self.tools, tc.name, tc.arguments)
            if self.overlay is not None:
                self.overlay.set_orb_state("thinking")
            try:
                parsed = json.loads(result_json)
                if isinstance(parsed, dict) and parsed.get("aborted"):
                    reason = parsed.get("reason", "human_override")
                    if reason in ("human_mouse_override", "human_keyboard_override"):
                        return f"Stepping back, {self.config.user_title}—you have the controls."
                    return f"Halted right away, {self.config.user_title}."
            except json.JSONDecodeError:
                pass

            extra_hint = ""
            if tc.name == "see_screen" and "screenshot_path" in result_json:
                extra_hint = (
                    " Inspect `screenshot_path` with `view_file` if you need visual pixel detail, "
                    "then call the next UI tool or reply."
                )
            turn_prompt = (
                f"Tool result for `{tc.name}`: {result_json}.{extra_hint}\n"
                "Now either call another tool if needed or respond to the user as JARVIS (action='reply')."
            )

        return (
            f"I ran several checks, {self.config.user_title}, "
            "but couldn't quite wrap that up. Mind rephrasing?"
        )

    def _ask_structured_cli(self, client: Any, user_prompt: str) -> str:
        active_schemas = get_active_tool_schemas(include_uk_legal=self.config.enable_uk_legal)
        schema_json = build_jarvis_schema_json([item["function"]["name"] for item in active_schemas])
        if self._cli_conversation_id is None:
            turn_prompt = (
                f"{build_system_prompt(self.config.user_title, self.memory, query=self._last_query, memory_token_budget=self.config.memory_token_budget)}\n\n"
                f"{format_tools_catalog(include_gmail_tools=True, include_uk_legal=self.config.enable_uk_legal)}\n\n"
                "Respond strictly as JSON matching the schema: action='tool_call' with tool_name and tool_args_json, "
                "or action='reply' with text for your spoken JARVIS response.\n\n"
                f"User request: {user_prompt}"
            )
        else:
            turn_prompt = (
                f"Current time: {datetime.datetime.now().strftime('%I:%M %p')}.\n"
                f"User request: {user_prompt}"
            )

        for _ in range(MAX_TOOL_ROUNDS):
            if self.tools.abort_event.is_set():
                return f"All yours, {self.config.user_title}—I've stepped back from the controls."
            response = client.chat_turn(
                turn_prompt,
                schema_json=schema_json,
                conversation_id=self._cli_conversation_id,
            )
            if response.conversation_id:
                self._cli_conversation_id = response.conversation_id
            if not response.tool_calls:
                return response.content or f"Consider it noted, {self.config.user_title}."

            tc = response.tool_calls[0]
            if self.overlay is not None:
                self.overlay.set_orb_state("tool")
            _lane, result_json = self.lanes.run_single(self.tools, tc.name, tc.arguments)
            if self.overlay is not None:
                self.overlay.set_orb_state("thinking")
            turn_prompt = (
                f"Tool result for `{tc.name}`: {result_json}.\n"
                "Call another tool if needed or respond as JARVIS (action='reply')."
            )
        return f"I ran several checks, {self.config.user_title}, but couldn't quite wrap that up."

    def _ask_local_llm(
        self,
        prompt: str,
        image_path: Path | None = None,
        client: Any | None = None,
    ) -> str:
        active_client = client or self.llm
        active_tools = get_active_tool_schemas(include_uk_legal=self.config.enable_uk_legal)
        self.history.append({"role": "user", "content": prompt})
        self._trim_history()

        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": build_system_prompt(
                    self.config.user_title,
                    self.memory,
                    query=self._last_query,
                    memory_token_budget=self.config.memory_token_budget,
                ),
            },
            *self.history,
        ]

        for round_idx in range(MAX_TOOL_ROUNDS):
            if self.tools.abort_event.is_set():
                return f"Stepping back, {self.config.user_title}—you have the controls."

            if image_path is not None and round_idx == 0:
                response = active_client.chat(messages, tools=active_tools, image_path=image_path)
            else:
                response = active_client.chat(messages, tools=active_tools)
            if not response.tool_calls:
                reply = response.content or f"Consider it noted, {self.config.user_title}."
                self.history.append({"role": "assistant", "content": reply})
                self._trim_history()
                return reply

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": response.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        },
                    }
                    for tc in response.tool_calls
                ],
            }
            messages.append(assistant_msg)

            for tc in response.tool_calls:
                if tc.name in ("point_at", "highlight_box", "draw_circle", "draw_arrow", "draw_note", "draw_sketch"):
                    self._turn_guidance_only = True
                elif tc.name in ("click_at", "move_cursor", "drag_mouse", "click_ui_element", "type_in_ui_element"):
                    self._turn_guidance_only = False
            if self.overlay is not None:
                self.overlay.set_orb_state("tool")
            batch_results = self.lanes.run_batch(
                self.tools,
                [(tc.name, tc.arguments) for tc in response.tool_calls],
            )
            if self.overlay is not None:
                self.overlay.set_orb_state("thinking")
            for tc, (_lane, result_json) in zip(response.tool_calls, batch_results):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": result_json,
                    }
                )

        fallback = (
            f"I ran several checks, {self.config.user_title}, "
            "but couldn't wrap that up in time."
        )
        self.history.append({"role": "assistant", "content": fallback})
        return fallback

    def build_wake_greeting(self, check_emails: bool = True) -> str:
        """Build a concise, natural greeting when the laptop wakes up or logs in."""
        hour = datetime.datetime.now().hour
        if hour < 12:
            period = "Good morning"
        elif hour < 17:
            period = "Good afternoon"
        else:
            period = "Good evening"

        greeting = f"{period}, {self.config.user_title}. All systems are online."

        if check_emails and self.gmail.is_connected():
            try:
                unread = self.gmail.list_latest_emails(max_results=5, unread_only=True)
                count = len(unread)
                if count == 0:
                    greeting += " Your inbox is completely clear."
                elif count == 1:
                    sender = unread[0]["from"].split("<")[0].strip().strip('"')
                    greeting += f" You've got one unread email from {sender}."
                else:
                    greeting += f" You have {count} unread emails waiting."
            except GmailNotConfiguredError:
                pass
            except Exception as exc:
                logger.debug("Wake email check failed: %s", exc)

        return greeting

    def _trim_history(self) -> None:
        max_messages = max(2, self.config.max_history_turns * 2)
        if len(self.history) > max_messages:
            self.history = self.history[-max_messages:]
