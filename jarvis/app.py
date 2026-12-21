"""Native macOS menu bar app, global hotkey, wake greeting, and CLI for JARVIS."""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import threading
import time

from jarvis.assistant import JarvisAssistant
from jarvis.config import MODEL_SPEED_MAP, JarvisConfig, load_config, save_config
from jarvis.gmail_client import GmailNotConfiguredError
from jarvis.live_screen import GeminiLiveVisionBridge, get_shared_screen_stream
from jarvis.overlay import SkydiveOverlay
from jarvis.reflexes import is_stop_phrase
from jarvis.single_instance import SingleInstanceLock
from jarvis.ui_control import (
    JARVIS_EVENT_TAG,
    KEY_CODES,
    calibrate_pointer,
    capture_screen,
    get_active_context_hints,
    has_screen_capture_permission,
    is_accessibility_trusted,
    request_screen_capture_permission,
)
from jarvis.voice import VoiceEngine, ensure_microphone_permission, get_microphone_status
from jarvis.voice_security import SpeakerVerifier, WakeWordListener

logger = logging.getLogger(__name__)


def parse_hotkey_spec(spec: str) -> tuple[int, tuple[str, ...], int | None, str]:
    """Parse a hotkey spec like 'return+space' or 'option+shift+space'.

    Returns (main_keycode, modifiers, hold_keycode, display_label).
    """
    tokens = [tok.strip().lower() for tok in spec.split("+") if tok.strip()]
    mod_aliases = {
        "cmd": "command",
        "command": "command",
        "opt": "option",
        "option": "option",
        "alt": "option",
        "ctrl": "control",
        "control": "control",
        "shift": "shift",
    }
    symbols = {
        "control": "⌃",
        "option": "⌥",
        "shift": "⇧",
        "command": "⌘",
    }
    key_labels = {
        "space": "Space",
        "return": "Return",
        "enter": "Return",
        "tab": "Tab",
        "escape": "Esc",
        "esc": "Esc",
    }
    mods: list[str] = []
    keys: list[str] = []
    for tok in tokens:
        if tok in mod_aliases:
            canonical = mod_aliases[tok]
            if canonical not in mods:
                mods.append(canonical)
        elif tok in KEY_CODES:
            keys.append(tok)

    hold_key: str | None = None
    if len(keys) >= 2:
        hold_key = keys[0]
        main_key = keys[-1]
    elif len(keys) == 1:
        main_key = keys[0]
    else:
        hold_key = "return"
        main_key = "space"

    if not mods and hold_key is None:
        mods = ["option", "shift"]

    hold_code = KEY_CODES[hold_key] if hold_key is not None else None
    main_code = KEY_CODES.get(main_key, 49)
    ordered_mods = tuple(m for m in ("control", "option", "shift", "command") if m in mods)

    mod_label = "".join(symbols[m] for m in ordered_mods)
    main_label = key_labels.get(main_key, main_key.upper())
    if hold_key is not None:
        hold_label = key_labels.get(hold_key, hold_key.upper())
        display = f"{mod_label}{hold_label}+{main_label}"
    else:
        display = f"{mod_label}{main_label}"
    return main_code, ordered_mods, hold_code, display


def configure_logging(cfg: JarvisConfig) -> None:
    cfg.dir_path.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.FileHandler(cfg.log_file, encoding="utf-8"),
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


def run_cli(cfg: JarvisConfig) -> int:
    """Interactive terminal loop for testing JARVIS without the menu bar UI."""
    voice = VoiceEngine(
        cfg.voice_name,
        cfg.voice_rate,
        cfg.whisper_model,
        tts_engine=cfg.tts_engine,
        neural_voice=cfg.neural_voice,
        caramel_voice=cfg.caramel_voice,
        caramel_tone=cfg.caramel_tone,
        caramel_steps=cfg.caramel_steps,
        caramel_dir=cfg.caramel_dir,
    )
    assistant = JarvisAssistant(cfg, voice=voice)
    print("J.A.R.V.I.S. CLI ready. Type a command, ':voice' to speak, ':new' to reset, or ':quit' to exit.")
    print(f"Status -> {assistant.backend_status_summary()} | {assistant.gmail.status_summary()}")

    while True:
        try:
            text = input("\nYou > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nShutting down.")
            return 0

        if not text:
            continue
        if text.lower() in (":quit", ":exit", "quit", "exit"):
            return 0
        if text.lower() == ":new":
            assistant.reset_history()
            print("Started a fresh conversation.")
            continue
        if text.lower() == ":voice":
            print("Listening...")
            text = voice.listen_and_transcribe(
                silence_duration=cfg.silence_duration_seconds,
                max_seconds=cfg.max_record_seconds,
                listen_timeout=cfg.listen_timeout_seconds,
            )
            print(f"Heard > {text or '(nothing)'}")
            if not text:
                continue

        reply = assistant.ask(text)
        print(f"JARVIS > {reply}")
        voice.speak(reply, wait=False)


def _preload_site_dependent_modules() -> None:
    """Pre-import lazy modules that touch `site` while still on the main thread.

    When launched from JARVIS.app's sitecustomize.py hook, the main thread owns
    importlib's `_ModuleLock("site")` for the lifetime of the runloop. Importing
    `playwright.sync_api` (whose stack_trace module executes `import site`) here
    prevents background worker threads from deadlocking on `_lock_unlock_module`.
    """
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:
        pass


def run_menubar_app(cfg: JarvisConfig) -> int:
    """Launch the native macOS NSStatusBar app with global hotkey and wake greeting."""
    import Cocoa
    import objc
    from PyObjCTools import AppHelper

    _preload_site_dependent_modules()
    overlay = SkydiveOverlay()
    voice = VoiceEngine(
        cfg.voice_name,
        cfg.voice_rate,
        cfg.whisper_model,
        tts_engine=cfg.tts_engine,
        neural_voice=cfg.neural_voice,
        caramel_voice=cfg.caramel_voice,
        caramel_tone=cfg.caramel_tone,
        caramel_steps=cfg.caramel_steps,
        caramel_dir=cfg.caramel_dir,
        on_speak_level=lambda lvl: overlay.set_orb_state("speaking", lvl),
    )
    assistant = JarvisAssistant(cfg, overlay=overlay, voice=voice)
    speaker_verifier = SpeakerVerifier(cfg.voice_profile_file)
    hotkey_code, hotkey_mods, hotkey_hold_code, hotkey_label = parse_hotkey_spec(cfg.hotkey)
    circle_code, circle_mods, _, circle_label = parse_hotkey_spec(cfg.circle_hotkey)

    class JarvisDelegate(Cocoa.NSObject):
        def init(self):
            self = objc.super(JarvisDelegate, self).init()
            if self is None:
                return None
            self._busy_lock = threading.Lock()
            self._is_listening = False
            self._is_processing = False
            self._stop_listen_event: threading.Event | None = None
            self._last_wake_ts = 0.0
            self._last_esc_ts = 0.0
            self._hold_key_down = False
            self._hold_key_ts = 0.0
            self._hotkey_down_ts = 0.0
            self._pending_circle: dict | None = None
            self._event_tap = None
            self._tap_source = None
            self._status_item = None
            self._llm_item = None
            self._gmail_item = None
            self._perm_item = None
            self._bg_item = None
            self._vision_item = None
            self._orb_item = None
            self._ptt_item = None
            self._quiet_item = None
            self._wake_item = None
            self._enroll_item = None
            self._tts_item = None
            self._speed_item = None
            self._model_speed_item = None
            self._exec_mode_item = None
            self._dock_item = None
            self._last_reply_item = None
            self._console_win = None
            self._console_text = None
            self._console_input = None
            self._global_monitor = None
            self._local_monitor = None
            self._live_vision_bridge = None
            self._wake_listener: WakeWordListener | None = None
            return self

        def _start_live_screen_pipeline(self) -> None:
            if not (cfg.watch_screen and cfg.live_stream_screen and has_screen_capture_permission()):
                return
            stream = get_shared_screen_stream()
            on_frame = None
            gemini_key = cfg.resolved_gemini_api_key()
            if cfg.gemini_live_vision and gemini_key:
                bridge = GeminiLiveVisionBridge(api_key=gemini_key, model=cfg.live_model)
                if bridge.start():
                    self._live_vision_bridge = bridge
                    on_frame = bridge.push_frame
            ok, msg = stream.start(
                fps=cfg.stream_fps,
                mirror_path=cfg.dir_path / "live_frame.jpg",
                on_frame=on_frame,
            )
            logger.info("Live screen stream -> ok=%s (%s)", ok, msg)
            if is_accessibility_trusted(prompt=False):
                cal = calibrate_pointer(
                    probe=True,
                    offset_x=cfg.click_offset_x,
                    offset_y=cfg.click_offset_y,
                )
                probe_info = cal.get("probe", {})
                logger.info(
                    "Pointer calibration probe -> scale=%sx menu_bar_height=%s menu_bar_offset_y=%s error_pt=%s zero_offset=%s",
                    cal.get("backing_scale"),
                    cal.get("menu_bar_height"),
                    cal.get("menu_bar_offset_y"),
                    probe_info.get("error_pt"),
                    probe_info.get("zero_offset_confirmed"),
                )

        def _is_interaction_busy(self) -> bool:
            with self._busy_lock:
                return self._is_listening or self._is_processing

        def _sync_wake_listener(self) -> None:
            if cfg.wake_word_enabled and get_microphone_status() == "authorized":
                if self._wake_listener is None:
                    self._wake_listener = WakeWordListener(
                        voice=voice,
                        verifier=speaker_verifier,
                        on_wake=lambda trailing: AppHelper.callAfter(
                            self._on_wake_phrase, trailing
                        ),
                        is_busy=self._is_interaction_busy,
                        threshold=cfg.speaker_similarity_threshold,
                        on_orb_state=lambda st, lvl: overlay.set_orb_state(st, lvl),
                    )
                self._wake_listener.start()
            elif self._wake_listener is not None:
                self._wake_listener.stop()

        def _on_wake_phrase(self, trailing_command: str = "") -> None:
            self._start_voice_turn(direct_command=trailing_command)

        def applicationDidFinishLaunching_(self, _notification):
            overlay.set_on_stop(lambda: AppHelper.callAfter(self.onAbortAll_, None))
            overlay.set_on_orb_click(lambda: AppHelper.callAfter(self.onTalk_, None))
            overlay.set_on_orb_move(self._on_orb_moved)
            overlay.init_on_main_thread(
                show_orb=cfg.show_orb,
                orb_mode=cfg.resolved_orb_mode(),
                orb_pos=cfg.orb_pos,
            )
            overlay.set_orb_state("idle")
            assistant.background.set_on_notify(self._on_background_notify)
            assistant.background.start_watcher(interval_seconds=60.0)
            self._setup_menu_bar()
            self._register_wake_observer()
            self._register_hotkey()
            threading.Thread(target=voice.preload_stt, daemon=True).start()
            threading.Thread(target=self._start_live_screen_pipeline, daemon=True).start()
            threading.Thread(target=self._sync_wake_listener, daemon=True).start()
            threading.Thread(target=self._startup_greeting, daemon=True).start()

        def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _flag):
            self.onOpenConsole_(None)
            return True

        def _setup_menu_bar(self):
            status_bar = Cocoa.NSStatusBar.systemStatusBar()
            self._status_item = status_bar.statusItemWithLength_(
                Cocoa.NSVariableStatusItemLength
            )
            self._status_item.button().setTitle_("◈ JARVIS")

            menu = Cocoa.NSMenu.alloc().init()

            talk_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                f"Talk to JARVIS ({hotkey_label})", "onTalk:", ""
            )
            talk_item.setTarget_(self)
            menu.addItem_(talk_item)

            console_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Open Console (Voice + Text)...", "onOpenConsole:", ""
            )
            console_item.setTarget_(self)
            menu.addItem_(console_item)

            type_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Quick Type Command...", "onTypeCommand:", ""
            )
            type_item.setTarget_(self)
            menu.addItem_(type_item)

            circle_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                f"Circle-to-Ask ({circle_label})", "onCircleAsk:", ""
            )
            circle_item.setTarget_(self)
            menu.addItem_(circle_item)

            mac_audio_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Listen to Mac Audio (6s)", "onListenMacAudio:", ""
            )
            mac_audio_item.setTarget_(self)
            menu.addItem_(mac_audio_item)

            brief_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Brief Me (Emails & Status)", "onBriefMe:", ""
            )
            brief_item.setTarget_(self)
            menu.addItem_(brief_item)

            stop_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Stop Speaking / Abort Action (Esc×2)", "onAbortAll:", ""
            )
            stop_item.setTarget_(self)
            menu.addItem_(stop_item)

            self._vision_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._vision_title(), "onToggleVision:", ""
            )
            self._vision_item.setTarget_(self)
            menu.addItem_(self._vision_item)

            self._orb_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._orb_title(), "onToggleOrb:", ""
            )
            self._orb_item.setTarget_(self)
            menu.addItem_(self._orb_item)

            orb_reset_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Reset Orb Position", "onResetOrbPosition:", ""
            )
            orb_reset_item.setTarget_(self)
            menu.addItem_(orb_reset_item)

            self._ptt_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._ptt_title(), "onToggleHoldToTalk:", ""
            )
            self._ptt_item.setTarget_(self)
            menu.addItem_(self._ptt_item)

            self._quiet_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._quiet_title(), "onCycleQuietReset:", ""
            )
            self._quiet_item.setTarget_(self)
            menu.addItem_(self._quiet_item)

            stop_words_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Edit Stop Words...", "onEditStopWords:", ""
            )
            stop_words_item.setTarget_(self)
            menu.addItem_(stop_words_item)

            self._wake_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._wake_title(), "onToggleWakeWord:", ""
            )
            self._wake_item.setTarget_(self)
            menu.addItem_(self._wake_item)

            self._enroll_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._voice_profile_title(), "onEnrollVoiceProfile:", ""
            )
            self._enroll_item.setTarget_(self)
            menu.addItem_(self._enroll_item)

            self._speed_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._speed_title(), "onCycleSpeed:", ""
            )
            self._speed_item.setTarget_(self)
            menu.addItem_(self._speed_item)

            self._model_speed_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._model_speed_title(), "onCycleModelSpeed:", ""
            )
            self._model_speed_item.setTarget_(self)
            menu.addItem_(self._model_speed_item)

            self._exec_mode_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._exec_mode_title(), "onCycleExecutionMode:", ""
            )
            self._exec_mode_item.setTarget_(self)
            menu.addItem_(self._exec_mode_item)

            self._tts_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._tts_title(), "onCycleTTSEngine:", ""
            )
            self._tts_item.setTarget_(self)
            menu.addItem_(self._tts_item)

            preview_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Test Current Voice (Cached)", "onTestVoice:", ""
            )
            preview_item.setTarget_(self)
            menu.addItem_(preview_item)

            activity_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Activity & Token Summary (7d)...", "onShowActivity:", ""
            )
            activity_item.setTarget_(self)
            menu.addItem_(activity_item)

            self._dock_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                self._dock_title(), "onToggleDockIcon:", ""
            )
            self._dock_item.setTarget_(self)
            menu.addItem_(self._dock_item)

            mem_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Custom Instructions & Memory...", "onEditMemory:", ""
            )
            mem_item.setTarget_(self)
            menu.addItem_(mem_item)

            new_conv_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "New Conversation", "onNewConversation:", ""
            )
            new_conv_item.setTarget_(self)
            menu.addItem_(new_conv_item)

            menu.addItem_(Cocoa.NSMenuItem.separatorItem())

            self._llm_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "LLM: Checking...", None, ""
            )
            menu.addItem_(self._llm_item)

            self._gmail_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Gmail: Checking...", None, ""
            )
            menu.addItem_(self._gmail_item)

            self._perm_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Permissions: Checking...", None, ""
            )
            menu.addItem_(self._perm_item)

            self._bg_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Background Tasks: 0 active", None, ""
            )
            menu.addItem_(self._bg_item)

            self._last_reply_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Last Reply: —", None, ""
            )
            menu.addItem_(self._last_reply_item)

            menu.addItem_(Cocoa.NSMenuItem.separatorItem())

            perm_btn = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Grant Mic, Accessibility & Screen Permissions...", "onGrantPermissions:", ""
            )
            perm_btn.setTarget_(self)
            menu.addItem_(perm_btn)

            auth_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Connect Gmail Account...", "onConnectGmail:", ""
            )
            auth_item.setTarget_(self)
            menu.addItem_(auth_item)

            agy_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Sign in to Antigravity...", "onSignInAntigravity:", ""
            )
            agy_item.setTarget_(self)
            menu.addItem_(agy_item)

            setup_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Setup Wizard / Connect AI Brain...", "onOpenSetupWizard:", ""
            )
            setup_item.setTarget_(self)
            menu.addItem_(setup_item)

            refresh_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Refresh Status", "onRefreshStatus:", ""
            )
            refresh_item.setTarget_(self)
            menu.addItem_(refresh_item)

            cfg_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Open Config Folder (~/.jarvis)", "onOpenConfig:", ""
            )
            cfg_item.setTarget_(self)
            menu.addItem_(cfg_item)

            ledger_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Open Today's Action Ledger", "onOpenLedger:", ""
            )
            ledger_item.setTarget_(self)
            menu.addItem_(ledger_item)

            menu.addItem_(Cocoa.NSMenuItem.separatorItem())

            quit_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Quit JARVIS", "terminate:", "q"
            )
            menu.addItem_(quit_item)

            self._status_item.setMenu_(menu)
            self._refresh_status_async()

        def _set_bar_title(self, title: str):
            AppHelper.callAfter(self._status_item.button().setTitle_, title)

        def _update_last_reply(self, text: str):
            preview = text.replace("\n", " ").strip()
            if len(preview) > 58:
                preview = preview[:55] + "..."
            AppHelper.callAfter(
                self._last_reply_item.setTitle_, f"Last Reply: {preview}"
            )

        def _vision_title(self) -> str:
            return f"Live Screen Vision: {'ON' if cfg.watch_screen else 'OFF'}"

        def _orb_title(self) -> str:
            labels = {
                "always": "Always on screen",
                "active": "Only while active",
                "hidden": "Hidden",
            }
            mode = cfg.resolved_orb_mode()
            return f"Neural Orb HUD: {labels.get(mode, mode)}"

        def _ptt_title(self) -> str:
            return f"Hold-to-Talk (Release to Send): {'ON' if cfg.hold_to_talk else 'OFF'}"

        def _quiet_title(self) -> str:
            secs = int(cfg.session_idle_reset_seconds)
            label = "Off" if secs <= 0 else (f"{secs // 60}m" if secs >= 60 and secs % 60 == 0 else f"{secs}s")
            return f"Quiet-Time Session Reset: {label}"

        def _on_orb_moved(self, x: float, y: float) -> None:
            cfg.orb_pos = [round(x, 1), round(y, 1)]
            save_config(cfg)

        def _wake_title(self) -> str:
            return f"Hands-Free Wake ('Jarvis'): {'ON' if cfg.wake_word_enabled else 'OFF'}"

        def _voice_profile_title(self) -> str:
            if speaker_verifier.is_enrolled:
                return f"Re-enroll Voice Profile ({speaker_verifier.sample_count} samples)..."
            return "Enroll Voice Profile (4s)..."

        def _speed_title(self) -> str:
            return f"Pointer Speed: {cfg.cursor_speed.title()}"

        def _model_speed_title(self) -> str:
            return f"Model Speed: {cfg.model_speed.title()}"

        def _exec_mode_title(self) -> str:
            labels = {
                "full_auto": "Full Auto",
                "ask_first": "Ask First",
                "read_only": "Read-Only",
            }
            return f"Safety Mode: {labels.get(cfg.execution_mode, cfg.execution_mode)}"

        def _confirm_tool_action(self, tool_name: str, arguments: dict) -> bool:
            """Prompt locally on the main thread when Safety Mode is 'Ask First'."""
            result_holder = [False]
            done = threading.Event()

            def _ask():
                try:
                    Cocoa.NSApp.activateIgnoringOtherApps_(True)
                    alert = Cocoa.NSAlert.alloc().init()
                    alert.setMessageText_(f"Allow J.A.R.V.I.S. to run '{tool_name}'?")
                    summary = ", ".join(f"{k}={str(v)[:60]}" for k, v in (arguments or {}).items())
                    alert.setInformativeText_(summary or "No arguments.")
                    alert.addButtonWithTitle_("Allow")
                    alert.addButtonWithTitle_("Deny")
                    result_holder[0] = alert.runModal() == Cocoa.NSAlertFirstButtonReturn
                finally:
                    done.set()

            if threading.current_thread() is threading.main_thread():
                _ask()
            else:
                AppHelper.callAfter(_ask)
                done.wait(timeout=60.0)
            return result_holder[0]

        def _tts_title(self) -> str:
            labels = {
                "caramel": f"Voice Engine: Caramel-2 ({cfg.caramel_voice.replace('caramel-2-', '').title()})",
                "neural": "Voice Engine: Neural (Edge)",
                "system": "Voice Engine: macOS System",
            }
            return labels.get(cfg.tts_engine, f"Voice Engine: {cfg.tts_engine}")

        def _dock_title(self) -> str:
            return f"Show Dock Icon: {'ON' if cfg.show_dock_icon else 'OFF'}"

        def _append_console(self, speaker: str, text: str) -> None:
            if self._console_text is None:
                return
            ts = time.strftime("%H:%M")
            line = f"[{ts}] {speaker}: {text}\n\n"
            storage = self._console_text.textStorage()
            attrs = {
                Cocoa.NSFontAttributeName: Cocoa.NSFont.systemFontOfSize_(13.0),
                Cocoa.NSForegroundColorAttributeName: Cocoa.NSColor.labelColor(),
            }
            attr_str = Cocoa.NSAttributedString.alloc().initWithString_attributes_(
                line, attrs
            )
            storage.appendAttributedString_(attr_str)
            self._console_text.scrollRangeToVisible_(
                Cocoa.NSMakeRange(storage.length(), 0)
            )

        def _on_background_notify(self, _title: str, message: str) -> None:
            AppHelper.callAfter(self._append_console, "JARVIS (Background)", message)
            AppHelper.callAfter(self._update_last_reply, message)
            self._refresh_status_async()
            with self._busy_lock:
                busy = self._is_listening or self._is_processing
            if not busy and not voice.is_speaking:
                voice.speak(message, wait=False)

        def _refresh_status_async(self):
            def worker():
                llm_status = assistant.backend_status_summary()
                if assistant.gmail.is_connected():
                    gmail_status = "Gmail: Connected (OAuth)"
                elif assistant.agy.has_gmail_plugin() and assistant.agy.auth_status()[0]:
                    gmail_status = "Gmail: Connected (Antigravity Plugin)"
                else:
                    gmail_status = assistant.gmail.status_summary()
                mic = get_microphone_status()
                ax = is_accessibility_trusted()
                scr = has_screen_capture_permission()
                mic_label = "Mic: OK" if mic == "authorized" else f"Mic: {mic.replace('_', ' ').title()}"
                ax_label = "AX: OK" if ax else "AX: Off"
                scr_label = "Screen: OK" if scr else "Screen: Off"
                bg_active = assistant.background.active_count()
                AppHelper.callAfter(self._llm_item.setTitle_, llm_status)
                AppHelper.callAfter(self._gmail_item.setTitle_, gmail_status)
                AppHelper.callAfter(self._perm_item.setTitle_, f"{mic_label} | {ax_label} | {scr_label}")
                if self._bg_item is not None:
                    AppHelper.callAfter(self._bg_item.setTitle_, f"Background Tasks: {bg_active} active")

            threading.Thread(target=worker, daemon=True).start()

        def _register_wake_observer(self):
            ws_nc = Cocoa.NSWorkspace.sharedWorkspace().notificationCenter()
            ws_nc.addObserver_selector_name_object_(
                self,
                "onSystemWake:",
                Cocoa.NSWorkspaceDidWakeNotification,
                None,
            )

        def _register_hotkey(self):
            import Quartz

            cg_mod_flags = {
                "command": Quartz.kCGEventFlagMaskCommand,
                "option": Quartz.kCGEventFlagMaskAlternate,
                "control": Quartz.kCGEventFlagMaskControl,
                "shift": Quartz.kCGEventFlagMaskShift,
            }
            cg_all_mods = (
                Quartz.kCGEventFlagMaskCommand
                | Quartz.kCGEventFlagMaskAlternate
                | Quartz.kCGEventFlagMaskControl
                | Quartz.kCGEventFlagMaskShift
            )
            cg_required = 0
            for m in hotkey_mods:
                cg_required |= cg_mod_flags[m]
            cg_circle_required = 0
            for m in circle_mods:
                cg_circle_required |= cg_mod_flags[m]

            def process_key(code: int, flags: int, is_down: bool, is_repeat: bool) -> bool:
                """Return True if key event should be swallowed."""
                now = time.time()
                if hotkey_hold_code is not None and code == hotkey_hold_code:
                    if is_down:
                        if not is_repeat:
                            self._hold_key_down = True
                            self._hold_key_ts = now
                    else:
                        self._hold_key_down = False
                        if cfg.hold_to_talk and self._is_listening and self._hotkey_down_ts > 0 and (now - self._hotkey_down_ts) >= 0.28:
                            self._hotkey_down_ts = 0.0
                            if self._stop_listen_event is not None:
                                self._stop_listen_event.set()
                    return False

                if not is_down:
                    if code == hotkey_code and cfg.hold_to_talk and self._is_listening and self._hotkey_down_ts > 0 and (now - self._hotkey_down_ts) >= 0.28:
                        self._hotkey_down_ts = 0.0
                        if self._stop_listen_event is not None:
                            self._stop_listen_event.set()
                        return True
                    return False

                if is_repeat:
                    return False

                # Escape pressed twice within 0.6s -> emergency Skydive abort
                if code == 53:
                    if now - self._last_esc_ts <= 0.6:
                        self._last_esc_ts = 0.0
                        AppHelper.callAfter(self.onAbortAll_, None)
                    else:
                        self._last_esc_ts = now
                    return False

                if code == circle_code and (flags & cg_all_mods) == cg_circle_required:
                    AppHelper.callAfter(self.onCircleAsk_, None)
                    return True

                if code == hotkey_code and (flags & cg_all_mods) == cg_required:
                    if hotkey_hold_code is not None:
                        if self._hold_key_down and (now - self._hold_key_ts <= 3.0):
                            self._hotkey_down_ts = now
                            AppHelper.callAfter(self.onTalk_, None)
                            return True
                        return False
                    self._hotkey_down_ts = now
                    AppHelper.callAfter(self.onTalk_, None)
                    return True
                return False

            def tap_callback(_proxy, event_type, event, _refcon):
                try:
                    if event_type in (
                        Quartz.kCGEventTapDisabledByTimeout,
                        Quartz.kCGEventTapDisabledByUserInput,
                    ):
                        if self._event_tap is not None:
                            Quartz.CGEventTapEnable(self._event_tap, True)
                        return event

                    if event_type in (Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp):
                        user_data = int(
                            Quartz.CGEventGetIntegerValueField(
                                event, Quartz.kCGEventSourceUserData
                            )
                        )
                        if user_data == JARVIS_EVENT_TAG:
                            return event
                        code = int(
                            Quartz.CGEventGetIntegerValueField(
                                event, Quartz.kCGKeyboardEventKeycode
                            )
                        )
                        flags = int(Quartz.CGEventGetFlags(event))
                        is_repeat = bool(
                            Quartz.CGEventGetIntegerValueField(
                                event, Quartz.kCGKeyboardEventAutorepeat
                            )
                        )
                        is_down = event_type == Quartz.kCGEventKeyDown
                        # Physical human typing overrides autonomous UI control immediately.
                        if is_down and assistant.tools.is_ui_busy and code not in (hotkey_code, hotkey_hold_code):
                            AppHelper.callAfter(self.onAbortAll_, None)
                        if process_key(code, flags, is_down, is_repeat):
                            return None
                except Exception:
                    pass
                return event

            tap_mask = (1 << Quartz.kCGEventKeyDown) | (1 << Quartz.kCGEventKeyUp)
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGHIDEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionDefault,
                tap_mask,
                tap_callback,
                None,
            )
            if tap is not None:
                source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
                Quartz.CFRunLoopAddSource(
                    Quartz.CFRunLoopGetMain(), source, Quartz.kCFRunLoopCommonModes
                )
                Quartz.CGEventTapEnable(tap, True)
                self._event_tap = tap
                self._tap_source = source
                logger.info("Registered CGEventTap hotkey: %s", hotkey_label)
                return

            # Fallback to NSEvent monitors if EventTap creation is unavailable.
            mask = Cocoa.NSEventMaskKeyDown | Cocoa.NSEventMaskKeyUp
            ns_mod_flags = {
                "command": Cocoa.NSEventModifierFlagCommand,
                "option": Cocoa.NSEventModifierFlagOption,
                "control": Cocoa.NSEventModifierFlagControl,
                "shift": Cocoa.NSEventModifierFlagShift,
            }
            ns_all_mods = (
                Cocoa.NSEventModifierFlagCommand
                | Cocoa.NSEventModifierFlagOption
                | Cocoa.NSEventModifierFlagControl
                | Cocoa.NSEventModifierFlagShift
            )
            ns_required = 0
            for m in hotkey_mods:
                ns_required |= ns_mod_flags[m]

            def handle_ns_event(event):
                try:
                    ev_type = event.type()
                    is_down = ev_type == Cocoa.NSEventTypeKeyDown
                    code = int(event.keyCode())
                    is_repeat = bool(event.isARepeat()) if is_down else False
                    raw_flags = event.modifierFlags()
                    mapped_flags = 0
                    for name, ns_bit in ns_mod_flags.items():
                        if raw_flags & ns_bit:
                            mapped_flags |= cg_mod_flags[name]
                    if process_key(code, mapped_flags, is_down, is_repeat):
                        return None
                except Exception:
                    pass
                return event

            self._global_monitor = (
                Cocoa.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                    mask, lambda ev: handle_ns_event(ev)
                )
            )
            self._local_monitor = (
                Cocoa.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                    mask, handle_ns_event
                )
            )

        def _startup_greeting(self):
            time.sleep(1.0)
            mic_status = get_microphone_status()
            if mic_status == "not_determined":
                AppHelper.callAfter(Cocoa.NSApp.activateIgnoringOtherApps_, True)
                ensure_microphone_permission(prompt=True)
                mic_status = get_microphone_status()
            ax_status = is_accessibility_trusted(prompt=False)
            scr_status = has_screen_capture_permission()
            logger.info(
                "Startup permissions -> mic=%s accessibility=%s screen=%s",
                mic_status,
                ax_status,
                scr_status,
            )
            self._refresh_status_async()
            if cfg.greet_on_wake:
                greeting = assistant.build_wake_greeting(
                    check_emails=cfg.brief_emails_on_wake
                )
                self._update_last_reply(greeting)
                self._set_bar_title("◈ Speaking…")
                voice.speak(greeting, wait=True)
                self._set_bar_title("◈ JARVIS")

        def onSystemWake_(self, _notification):
            if not cfg.greet_on_wake:
                return
            now = time.time()
            if now - self._last_wake_ts < cfg.wake_cooldown_seconds:
                return
            self._last_wake_ts = now

            def worker():
                time.sleep(2.5)
                self._refresh_status_async()
                greeting = assistant.build_wake_greeting(
                    check_emails=cfg.brief_emails_on_wake
                )
                self._update_last_reply(greeting)
                self._set_bar_title("◈ Speaking…")
                voice.speak(greeting, wait=True)
                self._set_bar_title("◈ JARVIS")

            threading.Thread(target=worker, daemon=True).start()

        def onCircleAsk_(self, _sender):
            def on_complete(selection):
                if not selection:
                    overlay.set_hud("")
                    return
                self._pending_circle = selection
                snap = selection.get("snapped_element")
                lbl = (
                    f" ({snap.get('label')})"
                    if isinstance(snap, dict) and snap.get("label")
                    else ""
                )
                overlay.set_hud(f"◈ Region captured{lbl} • Listening…")
                if get_microphone_status() == "authorized":
                    AppHelper.callAfter(self._start_voice_turn, "", selection)
                else:
                    AppHelper.callAfter(self.onTypeCommand_, None)

            overlay.begin_region_selection(
                cfg.dir_path / "circle_selection.png",
                on_complete,
            )

        def onTalk_(self, _sender):
            if voice.is_speaking:
                voice.stop_speaking()

            with self._busy_lock:
                if self._is_listening and self._stop_listen_event is not None:
                    self._stop_listen_event.set()
                    return
                if self._is_processing:
                    return
            self._start_voice_turn(direct_command="")

        def _start_voice_turn(self, direct_command: str = "", circle_selection: dict | None = None):
            circle_sel = circle_selection or self._pending_circle
            self._pending_circle = None
            with self._busy_lock:
                if self._is_listening or self._is_processing:
                    return
                if direct_command.strip():
                    self._is_processing = True
                    stop_ev = None
                else:
                    self._is_listening = True
                    self._stop_listen_event = threading.Event()
                    stop_ev = self._stop_listen_event

            def worker():
                try:
                    mic_status = get_microphone_status()
                    if not direct_command.strip():
                        if mic_status == "not_determined":
                            AppHelper.callAfter(Cocoa.NSApp.activateIgnoringOtherApps_, True)
                            granted, mic_status = ensure_microphone_permission(prompt=True)
                            self._refresh_status_async()
                        else:
                            granted = mic_status == "authorized"

                        if mic_status in ("denied",):
                            msg = (
                                f"Sir, macOS is blocking microphone access. "
                                "Click Grant Mic and Hotkey Permissions in the JARVIS menu."
                            )
                            self._update_last_reply(msg)
                            overlay.set_orb_state("speaking")
                            voice.speak(msg, wait=True)
                            return

                        if not granted and mic_status == "not_determined":
                            logger.warning("Microphone authorization timed out or was dismissed.")

                    precaptured = None
                    if cfg.watch_screen and has_screen_capture_permission():
                        shot = capture_screen(assistant.tools.screen_path)
                        if "path" in shot:
                            precaptured = {
                                "screenshot_path": shot["path"],
                                "width": shot["width"],
                                "height": shot["height"],
                                "pixel_width": shot.get("pixel_width"),
                                "pixel_height": shot.get("pixel_height"),
                                "backing_scale": shot.get("backing_scale"),
                                "cursor_x": shot.get("cursor_x"),
                                "cursor_y": shot.get("cursor_y"),
                                "stream_active": shot.get("stream_active"),
                                "stream_backend": shot.get("stream_backend"),
                                "frame_seq": shot.get("frame_seq"),
                            }

                    if direct_command.strip():
                        transcript = direct_command.strip()
                    else:
                        context_hint = get_active_context_hints().get("hint_text", "")
                        self._set_bar_title("◉ Listening…")
                        overlay.set_orb_state("listening", 0.15)
                        overlay.set_hud(f"◈ J.A.R.V.I.S. • Listening… ({hotkey_label} to finish)")
                        transcript = voice.listen_and_transcribe(
                            stop_event=stop_ev,
                            silence_duration=cfg.silence_duration_seconds,
                            max_seconds=cfg.max_record_seconds,
                            listen_timeout=cfg.listen_timeout_seconds,
                            on_level=lambda lvl: overlay.set_orb_state("listening", lvl),
                            context_hint=context_hint,
                        )
                        with self._busy_lock:
                            self._is_listening = False
                            self._is_processing = bool(transcript)

                        if transcript and cfg.speaker_verification_enabled and voice.last_audio is not None:
                            if speaker_verifier.is_enrolled:
                                verified, score = speaker_verifier.verify(
                                    voice.last_audio,
                                    threshold=cfg.speaker_similarity_threshold,
                                )
                                if verified:
                                    speaker_verifier.adapt(voice.last_audio)

                    if not transcript:
                        overlay.clear_all()
                        overlay.set_orb_state("idle", 0.0)
                        self._update_last_reply("No speech detected.")
                        self._set_bar_title("◈ JARVIS")
                        return

                    if is_stop_phrase(transcript, cfg.stop_words):
                        assistant.tools.abort_all()
                        voice.stop_speaking()
                        overlay.clear_all()
                        overlay.set_orb_state("idle", 0.0)
                        self._update_last_reply("Standing by.")
                        AppHelper.callAfter(self._append_console, "You", transcript)
                        AppHelper.callAfter(self._append_console, "JARVIS", f"Standing by, {cfg.user_title}.")
                        self._set_bar_title("◈ JARVIS")
                        return

                    logger.info("Heard: %s", transcript)
                    AppHelper.callAfter(self._append_console, "You", transcript)
                    self._set_bar_title("◎ Thinking…")
                    overlay.set_orb_state("thinking", 0.0)
                    overlay.set_hud("◈ J.A.R.V.I.S. • Thinking… (Esc×2 to abort)")
                    reply = assistant.ask(
                        transcript,
                        precaptured_screen=precaptured,
                        circle_selection=circle_sel,
                    )
                    logger.info("Reply: %s", reply)
                    AppHelper.callAfter(self._append_console, "JARVIS", reply)
                    self._update_last_reply(reply)
                    self._set_bar_title("◈ Speaking…")
                    overlay.set_orb_state("speaking", 0.4)
                    voice.speak(reply, wait=True)
                except Exception as exc:
                    logger.exception("Voice interaction failed")
                    overlay.set_orb_state("speaking", 0.3)
                    voice.speak(f"Apologies, {cfg.user_title}. {exc}", wait=True)
                finally:
                    overlay.set_hud("")
                    overlay.set_orb_state("idle", 0.0)
                    with self._busy_lock:
                        self._is_listening = False
                        self._is_processing = False
                        self._stop_listen_event = None
                    self._set_bar_title("◈ JARVIS")
                    self._refresh_status_async()

            threading.Thread(target=worker, daemon=True).start()

        def onTypeCommand_(self, _sender):
            Cocoa.NSApp.activateIgnoringOtherApps_(True)
            alert = Cocoa.NSAlert.alloc().init()
            alert.setMessageText_("Ask J.A.R.V.I.S.")
            alert.setInformativeText_("Type a request (e.g. 'What are my latest emails?'):")
            alert.addButtonWithTitle_("Send")
            alert.addButtonWithTitle_("Cancel")

            field = Cocoa.NSTextField.alloc().initWithFrame_(
                Cocoa.NSMakeRect(0, 0, 340, 24)
            )
            alert.setAccessoryView_(field)
            alert.window().setInitialFirstResponder_(field)

            if alert.runModal() != Cocoa.NSAlertFirstButtonReturn:
                return
            prompt = str(field.stringValue()).strip()
            if not prompt:
                return
            circle_sel = self._pending_circle
            self._pending_circle = None

            def worker():
                AppHelper.callAfter(self._append_console, "You", prompt)
                self._set_bar_title("◎ Thinking…")
                reply = assistant.ask(prompt, circle_selection=circle_sel)
                AppHelper.callAfter(self._append_console, "JARVIS", reply)
                self._update_last_reply(reply)
                self._set_bar_title("◈ Speaking…")
                voice.speak(reply, wait=True)
                self._set_bar_title("◈ JARVIS")
                self._refresh_status_async()

            threading.Thread(target=worker, daemon=True).start()

        def onOpenConsole_(self, _sender):
            if self._console_win is None:
                w, h = 480.0, 520.0
                win = Cocoa.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                    Cocoa.NSMakeRect(160, 180, w, h),
                    Cocoa.NSWindowStyleMaskTitled
                    | Cocoa.NSWindowStyleMaskClosable
                    | Cocoa.NSWindowStyleMaskResizable
                    | Cocoa.NSWindowStyleMaskMiniaturizable,
                    Cocoa.NSBackingStoreBuffered,
                    False,
                )
                win.setTitle_("J.A.R.V.I.S. • Live Voice & Text Console")
                win.setReleasedWhenClosed_(False)

                content = win.contentView()
                scroll = Cocoa.NSScrollView.alloc().initWithFrame_(
                    Cocoa.NSMakeRect(12, 54, w - 24, h - 66)
                )
                scroll.setHasVerticalScroller_(True)
                scroll.setAutoresizingMask_(
                    Cocoa.NSViewWidthSizable | Cocoa.NSViewHeightSizable
                )
                tv = Cocoa.NSTextView.alloc().initWithFrame_(
                    Cocoa.NSMakeRect(0, 0, w - 40, h - 66)
                )
                tv.setEditable_(False)
                tv.setRichText_(True)
                tv.setAutoresizingMask_(Cocoa.NSViewWidthSizable)
                scroll.setDocumentView_(tv)
                content.addSubview_(scroll)

                field = Cocoa.NSTextField.alloc().initWithFrame_(
                    Cocoa.NSMakeRect(12, 14, w - 178, 28)
                )
                field.setPlaceholderString_("Type to steer or ask JARVIS...")
                field.setTarget_(self)
                field.setAction_("onConsoleSend:")
                field.setAutoresizingMask_(Cocoa.NSViewWidthSizable)
                content.addSubview_(field)

                send_btn = Cocoa.NSButton.buttonWithTitle_target_action_(
                    "Send", self, "onConsoleSend:"
                )
                send_btn.setFrame_(Cocoa.NSMakeRect(w - 158, 12, 70, 32))
                send_btn.setAutoresizingMask_(Cocoa.NSViewMinXMargin)
                content.addSubview_(send_btn)

                talk_btn = Cocoa.NSButton.buttonWithTitle_target_action_(
                    "Talk", self, "onTalk:"
                )
                talk_btn.setFrame_(Cocoa.NSMakeRect(w - 84, 12, 72, 32))
                talk_btn.setAutoresizingMask_(Cocoa.NSViewMinXMargin)
                content.addSubview_(talk_btn)

                self._console_win = win
                self._console_text = tv
                self._console_input = field
                self._append_console(
                    "System",
                    f"Console ready. Press {hotkey_label} to speak, or type here seamlessly.",
                )

            Cocoa.NSApp.activateIgnoringOtherApps_(True)
            self._console_win.makeKeyAndOrderFront_(None)
            if self._console_input is not None:
                self._console_win.makeFirstResponder_(self._console_input)

        def onConsoleSend_(self, _sender):
            if self._console_input is None:
                return
            prompt = str(self._console_input.stringValue()).strip()
            if not prompt:
                return
            self._console_input.setStringValue_("")
            circle_sel = self._pending_circle
            self._pending_circle = None

            def worker():
                AppHelper.callAfter(self._append_console, "You", prompt)
                self._set_bar_title("◎ Thinking…")
                reply = assistant.ask(prompt, circle_selection=circle_sel)
                AppHelper.callAfter(self._append_console, "JARVIS", reply)
                self._update_last_reply(reply)
                self._set_bar_title("◈ Speaking…")
                voice.speak(reply, wait=True)
                self._set_bar_title("◈ JARVIS")
                self._refresh_status_async()

            threading.Thread(target=worker, daemon=True).start()

        def onListenMacAudio_(self, _sender):
            def worker():
                self._set_bar_title("◉ Mac Audio…")
                reply = assistant.ask(
                    "Listen to what is currently playing on my Mac speakers using listen_to_mac_audio and tell me what you hear."
                )
                AppHelper.callAfter(self._append_console, "JARVIS", reply)
                self._update_last_reply(reply)
                self._set_bar_title("◈ Speaking…")
                voice.speak(reply, wait=True)
                self._set_bar_title("◈ JARVIS")

            threading.Thread(target=worker, daemon=True).start()

        def onBriefMe_(self, _sender):
            def worker():
                self._set_bar_title("◎ Briefing…")
                reply = assistant.ask(
                    "Give me a concise briefing of my system status and my 5 latest emails."
                )
                self._update_last_reply(reply)
                self._set_bar_title("◈ Speaking…")
                voice.speak(reply, wait=True)
                self._set_bar_title("◈ JARVIS")

            threading.Thread(target=worker, daemon=True).start()

        def onAbortAll_(self, _sender):
            assistant.tools.abort_all()
            if self._is_processing:
                assistant.agy.reset_session()
            voice.stop_speaking()
            self._set_bar_title("◈ JARVIS")

        def onToggleVision_(self, _sender):
            cfg.watch_screen = not cfg.watch_screen
            save_config(cfg)
            self._vision_item.setTitle_(self._vision_title())
            if cfg.watch_screen and not has_screen_capture_permission():
                request_screen_capture_permission()
            self._refresh_status_async()

        def onToggleOrb_(self, _sender):
            order = ("always", "active", "hidden")
            cur = cfg.resolved_orb_mode()
            idx = order.index(cur) if cur in order else 0
            cfg.orb_mode = order[(idx + 1) % len(order)]
            cfg.show_orb = cfg.orb_mode != "hidden"
            save_config(cfg)
            overlay.set_orb_mode(cfg.orb_mode)
            self._orb_item.setTitle_(self._orb_title())

        def onResetOrbPosition_(self, _sender):
            cfg.orb_pos = None
            save_config(cfg)
            overlay.reset_orb_position()

        def onToggleHoldToTalk_(self, _sender):
            cfg.hold_to_talk = not cfg.hold_to_talk
            save_config(cfg)
            self._ptt_item.setTitle_(self._ptt_title())

        def onCycleQuietReset_(self, _sender):
            order = (30, 45, 90, 180, 0)
            cur = int(cfg.session_idle_reset_seconds)
            idx = order.index(cur) if cur in order else 2
            cfg.session_idle_reset_seconds = order[(idx + 1) % len(order)]
            save_config(cfg)
            self._quiet_item.setTitle_(self._quiet_title())

        def onEditStopWords_(self, _sender):
            Cocoa.NSApp.activateIgnoringOtherApps_(True)
            alert = Cocoa.NSAlert.alloc().init()
            alert.setMessageText_("Voice Stop Words")
            alert.setInformativeText_("Comma-separated phrases that immediately stop listening or active tasks:")
            alert.addButtonWithTitle_("Save")
            alert.addButtonWithTitle_("Reset Default")
            alert.addButtonWithTitle_("Cancel")
            field = Cocoa.NSTextField.alloc().initWithFrame_(Cocoa.NSMakeRect(0, 0, 360, 26))
            field.setStringValue_(", ".join(cfg.stop_words))
            alert.setAccessoryView_(field)
            alert.window().setInitialFirstResponder_(field)
            choice = alert.runModal()
            if choice == Cocoa.NSAlertFirstButtonReturn:
                raw = str(field.stringValue())
                words = [w.strip() for w in raw.split(",") if w.strip()]
                if words:
                    cfg.stop_words = words
                    save_config(cfg)
            elif choice == Cocoa.NSAlertSecondButtonReturn:
                cfg.stop_words = ["bas", "stop listening", "ruko", "ab mat suno", "bye"]
                save_config(cfg)

        def onTestVoice_(self, _sender):
            def worker():
                self._set_bar_title("◈ Previewing…")
                overlay.set_orb_state("speaking", 0.4)
                try:
                    info = voice.preview_voice(
                        sample_text=f"At your service, {cfg.user_title}. All systems are standing by.",
                        cache_dir=cfg.voice_preview_dir,
                        play=True,
                    )
                    tag = "cached" if info.get("cached") else "generated & cached"
                    self._update_last_reply(f"Voice preview ({info.get('voice')}, {tag}).")
                finally:
                    overlay.set_orb_state("idle", 0.0)
                    self._set_bar_title("◈ JARVIS")

            threading.Thread(target=worker, daemon=True).start()

        def onShowActivity_(self, _sender):
            Cocoa.NSApp.activateIgnoringOtherApps_(True)
            alert = Cocoa.NSAlert.alloc().init()
            alert.setMessageText_("J.A.R.V.I.S. • Activity & Usage (7 Days)")
            alert.setInformativeText_(assistant.ledger.format_summary(days=7))
            alert.addButtonWithTitle_("OK")
            alert.addButtonWithTitle_("Open Today's Ledger")
            if alert.runModal() == Cocoa.NSAlertSecondButtonReturn:
                self.onOpenLedger_(None)

        def onToggleWakeWord_(self, _sender):
            cfg.wake_word_enabled = not cfg.wake_word_enabled
            save_config(cfg)
            self._wake_item.setTitle_(self._wake_title())
            threading.Thread(target=self._sync_wake_listener, daemon=True).start()

        def onEnrollVoiceProfile_(self, _sender):
            with self._busy_lock:
                if self._is_listening or self._is_processing:
                    return
                self._is_listening = True

            def worker():
                try:
                    overlay.set_orb_state("listening", 0.25)
                    overlay.set_hud("◈ Recording your voiceprint (speak naturally for 4s)…")
                    voice.speak(
                        f"Please say: Hey Jarvis, systems online, for your voiceprint, {cfg.user_title}.",
                        wait=True,
                    )
                    audio = voice.record_utterance(
                        silence_duration=1.4,
                        max_seconds=4.5,
                        listen_timeout=4.0,
                        on_level=lambda lvl: overlay.set_orb_state("listening", lvl),
                    )
                    if audio is None:
                        voice.speak(f"I didn't hear enough speech to enroll, {cfg.user_title}.", wait=True)
                        return
                    ok, msg = speaker_verifier.enroll([audio], owner_name=cfg.user_title)
                    AppHelper.callAfter(self._enroll_item.setTitle_, self._voice_profile_title())
                    overlay.set_orb_state("speaking", 0.4)
                    voice.speak(
                        f"Voice profile locked in, {cfg.user_title}. I will recognize your voice for wake commands."
                        if ok
                        else msg,
                        wait=True,
                    )
                finally:
                    overlay.set_hud("")
                    overlay.set_orb_state("idle", 0.0)
                    with self._busy_lock:
                        self._is_listening = False

            threading.Thread(target=worker, daemon=True).start()

        def onCycleSpeed_(self, _sender):
            order = ("normal", "deliberate", "fast")
            idx = order.index(cfg.cursor_speed) if cfg.cursor_speed in order else 0
            cfg.cursor_speed = order[(idx + 1) % len(order)]
            assistant.tools.cursor_speed = cfg.cursor_speed
            save_config(cfg)
            self._speed_item.setTitle_(self._speed_title())

        def onCycleModelSpeed_(self, _sender):
            order = ("fast", "balanced", "deep")
            idx = order.index(cfg.model_speed) if cfg.model_speed in order else 0
            cfg.model_speed = order[(idx + 1) % len(order)]
            cfg.antigravity_model = MODEL_SPEED_MAP[cfg.model_speed]
            assistant.agy.model = cfg.resolved_antigravity_model()
            save_config(cfg)
            self._model_speed_item.setTitle_(self._model_speed_title())
            self._refresh_status_async()

        def onCycleExecutionMode_(self, _sender):
            order = ("full_auto", "ask_first", "read_only")
            idx = order.index(cfg.execution_mode) if cfg.execution_mode in order else 0
            cfg.execution_mode = order[(idx + 1) % len(order)]
            assistant.tools.execution_mode = cfg.execution_mode
            save_config(cfg)
            if self._exec_mode_item is not None:
                self._exec_mode_item.setTitle_(self._exec_mode_title())

        def onCycleTTSEngine_(self, _sender):
            order = ("caramel", "neural", "system")
            idx = order.index(cfg.tts_engine) if cfg.tts_engine in order else 0
            cfg.tts_engine = order[(idx + 1) % len(order)]
            voice.tts_engine = cfg.tts_engine
            if cfg.tts_engine != "caramel":
                voice.unload_caramel()
            save_config(cfg)
            self._tts_item.setTitle_(self._tts_title())

        def onToggleDockIcon_(self, _sender):
            cfg.show_dock_icon = not cfg.show_dock_icon
            save_config(cfg)
            self._dock_item.setTitle_(self._dock_title())
            policy = (
                Cocoa.NSApplicationActivationPolicyRegular
                if cfg.show_dock_icon
                else Cocoa.NSApplicationActivationPolicyAccessory
            )
            Cocoa.NSApp.setActivationPolicy_(policy)

        def onEditMemory_(self, _sender):
            Cocoa.NSApp.activateIgnoringOtherApps_(True)
            alert = Cocoa.NSAlert.alloc().init()
            alert.setMessageText_("Custom Instructions & Persistent Memory")
            memories = assistant.memory.list_memories()
            mem_preview = ", ".join(memories.keys()) if memories else "(none saved yet)"
            alert.setInformativeText_(
                f"Enter custom instructions (e.g. 'Prefer Apple Mail over Gmail').\n"
                f"Saved memories ({len(memories)}): {mem_preview}"
            )
            alert.addButtonWithTitle_("Save Instructions")
            alert.addButtonWithTitle_("Clear Memories")
            alert.addButtonWithTitle_("Cancel")

            scroll = Cocoa.NSScrollView.alloc().initWithFrame_(
                Cocoa.NSMakeRect(0, 0, 380, 120)
            )
            scroll.setHasVerticalScroller_(True)
            tv = Cocoa.NSTextView.alloc().initWithFrame_(
                Cocoa.NSMakeRect(0, 0, 365, 120)
            )
            tv.setString_(assistant.memory.load_instructions())
            scroll.setDocumentView_(tv)
            alert.setAccessoryView_(scroll)

            choice = alert.runModal()
            if choice == Cocoa.NSAlertFirstButtonReturn:
                assistant.memory.save_instructions(str(tv.string()))
                assistant.reset_history()
            elif choice == Cocoa.NSAlertSecondButtonReturn:
                assistant.memory.reset_memories()
                assistant.reset_history()

        def onNewConversation_(self, _sender):
            assistant.reset_history()
            overlay.clear_all()
            self._update_last_reply("Started a fresh conversation.")

        def onSignInAntigravity_(self, _sender):
            exe = assistant.agy.binary()
            if not exe:
                Cocoa.NSApp.activateIgnoringOtherApps_(True)
                alert = Cocoa.NSAlert.alloc().init()
                alert.setMessageText_("Antigravity CLI Not Found")
                alert.setInformativeText_(
                    "Install the Antigravity CLI in Terminal:\n"
                    "curl -fsSL https://antigravity.google/cli/install.sh | bash"
                )
                alert.addButtonWithTitle_("OK")
                alert.runModal()
                return
            subprocess.Popen(
                [
                    "/usr/bin/osascript",
                    "-e",
                    f'tell application "Terminal" to do script "{exe} login"',
                    "-e",
                    'tell application "Terminal" to activate',
                ]
            )

        def onRefreshStatus_(self, _sender):
            self._refresh_status_async()

        def onOpenSetupWizard_(self, _sender):
            def worker():
                from jarvis.setup_wizard import run_setup_wizard_gui

                if run_setup_wizard_gui(cfg):
                    assistant.reload_backends()
                    self._refresh_status_async()

            threading.Thread(target=worker, daemon=True).start()

        def onOpenConfig_(self, _sender):
            cfg.dir_path.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["/usr/bin/open", str(cfg.dir_path)])

        def onOpenLedger_(self, _sender):
            cfg.ledger_dir.mkdir(parents=True, exist_ok=True)
            today = assistant.ledger.today_file()
            target = today if today.exists() else cfg.ledger_dir
            subprocess.Popen(["/usr/bin/open", str(target)])

        def applicationWillTerminate_(self, _notification):
            if self._wake_listener is not None:
                self._wake_listener.stop()
            if self._live_vision_bridge is not None:
                self._live_vision_bridge.stop()
            overlay.stop_orb()
            get_shared_screen_stream().stop()
            voice.unload_caramel()
            assistant.agy.reset_session()
            assistant.background.stop_all()
            assistant.tools.abort_all()
            assistant.tools.close_browser()
            voice.stop_speaking()

        def onGrantPermissions_(self, _sender):
            mic = get_microphone_status()
            if mic == "not_determined":
                Cocoa.NSApp.activateIgnoringOtherApps_(True)
                ensure_microphone_permission(prompt=True)
                mic = get_microphone_status()
            ax = is_accessibility_trusted(prompt=True)
            scr = has_screen_capture_permission()
            if not scr:
                request_screen_capture_permission()
                scr = has_screen_capture_permission()
            self._refresh_status_async()

            Cocoa.NSApp.activateIgnoringOtherApps_(True)
            alert = Cocoa.NSAlert.alloc().init()
            alert.setMessageText_("JARVIS macOS Permissions")
            alert.setInformativeText_(
                f"Microphone: {mic.replace('_', ' ').title()}\n"
                f"Accessibility (Pointer, Keys & Hotkey): {'Granted' if ax else 'Not granted'}\n"
                f"Screen Recording (Live Screen Vision): {'Granted' if scr else 'Not granted'}\n\n"
                "Enable JARVIS in any pane below, then quit and reopen JARVIS if macOS asks."
            )
            alert.addButtonWithTitle_("Open Screen Recording Settings")
            alert.addButtonWithTitle_("Open Accessibility Settings")
            alert.addButtonWithTitle_("Open Microphone Settings")
            alert.addButtonWithTitle_("Close")
            choice = alert.runModal()
            if choice == Cocoa.NSAlertFirstButtonReturn:
                subprocess.Popen([
                    "/usr/bin/open",
                    "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenRecording",
                ])
            elif choice == Cocoa.NSAlertSecondButtonReturn:
                subprocess.Popen([
                    "/usr/bin/open",
                    "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
                ])
            elif choice == Cocoa.NSAlertThirdButtonReturn:
                subprocess.Popen([
                    "/usr/bin/open",
                    "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
                ])

        def onConnectGmail_(self, _sender):
            if not cfg.credentials_file.exists():
                Cocoa.NSApp.activateIgnoringOtherApps_(True)
                alert = Cocoa.NSAlert.alloc().init()
                if assistant.agy.has_gmail_plugin() and assistant.agy.auth_status()[0]:
                    alert.setMessageText_("Gmail Connected via Antigravity Plugin")
                    alert.setInformativeText_(
                        "JARVIS can already read, search, and draft your Gmail via your signed-in "
                        "Antigravity Gmail plugin.\n\n"
                        f"If you also want standalone OAuth (for instant wake email counts), save "
                        f"credentials.json at:\n{cfg.credentials_file}"
                    )
                else:
                    alert.setMessageText_("Gmail OAuth Setup Required")
                    alert.setInformativeText_(
                        f"Download an OAuth Desktop Client JSON from Google Cloud Console "
                        f"(enable Gmail API -> Credentials -> OAuth Client ID -> Desktop App) "
                        f"and save it as:\n{cfg.credentials_file}\n\n"
                        f"Then click 'Connect Gmail Account...' again."
                    )
                alert.addButtonWithTitle_("Open Google Cloud Console")
                alert.addButtonWithTitle_("Open ~/.jarvis Folder")
                alert.addButtonWithTitle_("Close")
                choice = alert.runModal()
                if choice == Cocoa.NSAlertFirstButtonReturn:
                    subprocess.Popen([
                        "/usr/bin/open",
                        "https://console.cloud.google.com/apis/credentials",
                    ])
                elif choice == Cocoa.NSAlertSecondButtonReturn:
                    self.onOpenConfig_(None)
                return

            def worker():
                try:
                    msg = assistant.gmail.authorize_interactive()
                    self._refresh_status_async()
                    voice.speak(msg, wait=False)
                except Exception as exc:
                    logger.exception("Gmail OAuth failed")
                    voice.speak(f"Gmail connection failed: {exc}", wait=False)

            threading.Thread(target=worker, daemon=True).start()

    app = Cocoa.NSApplication.sharedApplication()
    app.setActivationPolicy_(
        Cocoa.NSApplicationActivationPolicyRegular
        if cfg.show_dock_icon
        else Cocoa.NSApplicationActivationPolicyAccessory
    )
    delegate = JarvisDelegate.alloc().init()
    assistant.tools.confirm_callback = delegate._confirm_tool_action
    app.setDelegate_(delegate)
    AppHelper.runEventLoop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-platform J.A.R.V.I.S. voice & computer-use assistant")
    parser.add_argument("--cli", action="store_true", help="Run in interactive terminal mode")
    parser.add_argument("--setup", action="store_true", help="Run interactive first-time setup wizard")
    parser.add_argument("--setup-gui", action="store_true", help="Open graphical setup wizard")
    parser.add_argument("--auth-gmail", action="store_true", help="Connect Gmail OAuth account")
    parser.add_argument("--preload", action="store_true", help="Pre-download Whisper STT model")
    parser.add_argument("--doctor", action="store_true", help="Run self-diagnostics and exit")
    parser.add_argument("--json", action="store_true", help="Emit JSON output (used with --doctor)")
    parser.add_argument("--mcp", action="store_true", help="Expose J.A.R.V.I.S. desktop control as a stdio MCP server")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.doctor:
        from jarvis.doctor import format_doctor, run_doctor

        print(format_doctor(run_doctor(cfg), as_json=args.json))
        return 0

    if args.mcp:
        from jarvis.mcp_server import run_mcp_stdio

        return run_mcp_stdio(cfg)

    configure_logging(cfg)

    if args.setup:
        from jarvis.setup_wizard import run_setup_wizard_cli

        return 0 if run_setup_wizard_cli(cfg) else 1

    if args.setup_gui:
        from jarvis.setup_wizard import run_setup_wizard_gui

        return 0 if run_setup_wizard_gui(cfg) else 1

    if args.auth_gmail:
        assistant = JarvisAssistant(cfg)
        try:
            print(assistant.gmail.authorize_interactive())
            return 0
        except GmailNotConfiguredError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if args.preload:
        voice = VoiceEngine(cfg.voice_name, cfg.voice_rate, cfg.whisper_model)
        voice.preload_stt()
        print(f"Whisper model '{cfg.whisper_model}' ready.")
        return 0

    if args.cli:
        return run_cli(cfg)

    lock = SingleInstanceLock(cfg.dir_path / "jarvis.lock")
    if not lock.acquire():
        print("J.A.R.V.I.S. is already running.", file=sys.stderr)
        return 0

    try:
        if not cfg.setup_completed:
            from jarvis.setup_wizard import has_any_ready_provider, run_setup_wizard_gui

            if not has_any_ready_provider(cfg):
                run_setup_wizard_gui(cfg)
                cfg = load_config()

        if sys.platform == "win32":
            from jarvis.win_app import run_windows_tray_app

            return run_windows_tray_app(cfg)
        if sys.platform == "darwin":
            return run_menubar_app(cfg)
        return run_cli(cfg)
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
