# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone macOS JARVIS.app."""

import sys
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
        "jarvis.live_screen",
        "jarvis.llm",
        "jarvis.mcp_server",
        "jarvis.memory",
        "jarvis.overlay",
        "jarvis.reflexes",
        "jarvis.setup_wizard",
        "jarvis.single_instance",
        "jarvis.system_audio",
        "jarvis.tools",
        "jarvis.ui_control",
        "jarvis.voice",
        "jarvis.voice_security",
        "jarvis.workflows",
        "edge_tts",
        "faster_whisper",
        "sounddevice",
        "playwright.sync_api",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["jarvis.win_platform", "jarvis.win_app"],
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="JARVIS",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="JARVIS",
)

app = BUNDLE(
    coll,
    name="JARVIS.app",
    icon=None,
    bundle_identifier="com.local.jarvis",
    info_plist={
        "CFBundleName": "JARVIS",
        "CFBundleDisplayName": "J.A.R.V.I.S.",
        "CFBundleIdentifier": "com.local.jarvis",
        "CFBundleShortVersionString": "1.1.0",
        "LSUIElement": True,
        "NSMicrophoneUsageDescription": "JARVIS needs microphone access to transcribe your voice commands locally.",
        "NSAppleEventsUsageDescription": "JARVIS uses Apple Events to control apps, volume, and media playback.",
        "NSScreenCaptureUsageDescription": "JARVIS uses Screen Recording for live screen vision and audio capture.",
    },
)
