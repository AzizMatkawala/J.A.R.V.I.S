"""Windows System Tray app + global hotkey + Tk console/setup entry for JARVIS."""

from __future__ import annotations

import logging
import sys
import threading
import time
import webbrowser

from jarvis.assistant import JarvisAssistant
from jarvis.config import JarvisConfig, save_config
from jarvis.reflexes import is_stop_phrase
from jarvis.voice import VoiceEngine

logger = logging.getLogger(__name__)


def _make_tray_image():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([4, 4, 60, 60], fill=(10, 18, 30, 255), outline=(0, 224, 255, 255), width=4)
    draw.ellipse([18, 18, 46, 46], outline=(0, 180, 255, 220), width=3)
    draw.ellipse([26, 26, 38, 38], fill=(0, 240, 255, 255))
    return img


def run_windows_tray_app(cfg: JarvisConfig) -> int:
    """Launch JARVIS as a Windows system tray app with global hotkey and setup wizard."""
    try:
        import pystray
    except ImportError:
        print(
            "Windows tray dependency `pystray` is not installed. "
            "Run: pip install pystray Pillow pynput — or launch with `jarvis --cli`.",
            file=sys.stderr,
        )
        return 1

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
    busy_lock = threading.Lock()
    state = {"listening": False, "processing": False, "stop_ev": None}

    def start_voice_turn() -> None:
        if voice.is_speaking:
            voice.stop_speaking()
        with busy_lock:
            if state["listening"] and state["stop_ev"] is not None:
                state["stop_ev"].set()
                return
            if state["processing"]:
                return
            state["listening"] = True
            stop_ev = threading.Event()
            state["stop_ev"] = stop_ev

        def worker() -> None:
            try:
                from jarvis.win_platform import win_get_active_context_hints

                hint = win_get_active_context_hints().get("hint_text", "")
                text = voice.listen_and_transcribe(
                    stop_event=stop_ev,
                    silence_duration=cfg.silence_duration_seconds,
                    max_seconds=cfg.max_record_seconds,
                    listen_timeout=cfg.listen_timeout_seconds,
                    context_hint=hint,
                )
                with busy_lock:
                    state["listening"] = False
                    state["processing"] = bool(text)
                if not text:
                    return
                if is_stop_phrase(text, cfg.stop_words):
                    assistant.tools.abort_all()
                    voice.stop_speaking()
                    return
                reply = assistant.ask(text)
                voice.speak(reply, wait=True)
            except Exception as exc:
                logger.exception("Windows voice turn failed")
                voice.speak(f"Apologies, {cfg.user_title}. {exc}", wait=True)
            finally:
                with busy_lock:
                    state["listening"] = False
                    state["processing"] = False
                    state["stop_ev"] = None

        threading.Thread(target=worker, daemon=True).start()

    def open_quick_type() -> None:
        def _dialog() -> None:
            import tkinter as tk
            from tkinter import simpledialog

            root = tk.Tk()
            root.withdraw()
            prompt = simpledialog.askstring("Ask J.A.R.V.I.S.", "Type a request:", parent=root)
            root.destroy()
            if prompt and prompt.strip():
                reply = assistant.ask(prompt.strip())
                voice.speak(reply, wait=False)

        threading.Thread(target=_dialog, daemon=True).start()

    def open_setup() -> None:
        def _run() -> None:
            from jarvis.setup_wizard import run_setup_wizard_gui

            if run_setup_wizard_gui(cfg):
                save_config(cfg)
                assistant.reload_backends()

        threading.Thread(target=_run, daemon=True).start()

    def open_activity() -> None:
        def _show() -> None:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo(
                "J.A.R.V.I.S. • Activity & Usage (7 Days)",
                assistant.ledger.format_summary(days=7),
                parent=root,
            )
            root.destroy()

        threading.Thread(target=_show, daemon=True).start()

    # Register global hotkey via pynput (Ctrl+Alt+Space on Windows by default)
    listener = None
    try:
        from pynput import keyboard

        combo = "<ctrl>+<alt>+<space>" if "return" in cfg.hotkey.lower() else "<alt>+<shift>+<space>"
        listener = keyboard.GlobalHotKeys({combo: start_voice_turn})
        listener.start()
        logger.info("Registered Windows global hotkey: %s", combo)
    except Exception as exc:
        logger.warning("Global hotkey registration unavailable on Windows: %s", exc)

    # Launch background watcher & optional first-run wizard
    assistant.background.start_watcher(interval_seconds=60.0)
    threading.Thread(target=voice.preload_stt, daemon=True).start()
    if cfg.greet_on_wake:
        threading.Thread(
            target=lambda: (time.sleep(1.0), voice.speak(assistant.build_wake_greeting(check_emails=cfg.brief_emails_on_wake), wait=False)),
            daemon=True,
        ).start()

    def on_quit(icon, _item) -> None:
        if listener is not None:
            listener.stop()
        assistant.background.stop_all()
        assistant.tools.abort_all()
        voice.stop_speaking()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Talk to JARVIS (Ctrl+Alt+Space)", lambda _i, _it: start_voice_turn(), default=True),
        pystray.MenuItem("Type Command...", lambda _i, _it: open_quick_type()),
        pystray.MenuItem("Stop / Abort", lambda _i, _it: (assistant.tools.abort_all(), voice.stop_speaking())),
        pystray.MenuItem("Setup Wizard / Connect AI Brain...", lambda _i, _it: open_setup()),
        pystray.MenuItem("Activity & Token Summary (7d)", lambda _i, _it: open_activity()),
        pystray.MenuItem("Open Config Folder", lambda _i, _it: webbrowser.open(str(cfg.dir_path))),
        pystray.MenuItem("Quit JARVIS", on_quit),
    )
    tray = pystray.Icon("JARVIS", _make_tray_image(), "J.A.R.V.I.S.", menu)
    tray.run()
    return 0
