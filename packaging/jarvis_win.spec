# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone Windows JARVIS.exe."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

block_cipher = None
project_root = Path(SPECPATH).parent

extra_datas = [
    (str(project_root / "config.example.json"), "."),
    (str(project_root / "SETUP.md"), "."),
    *collect_data_files("faster_whisper"),
    *collect_data_files("edge_tts"),
]
extra_bins = [
    *collect_dynamic_libs("sounddevice"),
    *collect_dynamic_libs("ctranslate2"),
]

a = Analysis(
    [str(project_root / "jarvis" / "app.py")],
    pathex=[str(project_root)],
    binaries=extra_bins,
    datas=extra_datas,
    hiddenimports=[
        "jarvis.app",
        "jarvis.assistant",
        "jarvis.api_providers",
        "jarvis.cli_providers",
        "jarvis.config",
        "jarvis.doctor",
        "jarvis.hands_guard",
        "jarvis.keychain",
        "jarvis.lanes",
        "jarvis.ledger",
        "jarvis.llm",
        "jarvis.mcp_server",
        "jarvis.memory",
        "jarvis.reflexes",
        "jarvis.setup_wizard",
        "jarvis.single_instance",
        "jarvis.tools",
        "jarvis.voice",
        "jarvis.win_app",
        "jarvis.win_platform",
        "jarvis.workflows",
        "pystray",
        "pynput.keyboard._win32",
        "pynput.mouse._win32",
        "mss",
        "PIL",
        "keyring.backends.Windows",
        "edge_tts",
        "faster_whisper",
        "sounddevice",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["AppKit", "Cocoa", "Quartz", "ScreenCaptureKit", "AVFoundation", "EventKit", "objc"],
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="JARVIS-Windows",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    runtime_tmpdir=None,
    console=False,
)
