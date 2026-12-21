"""Configuration management for JARVIS."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from jarvis.keychain import get_secret, set_secret

DEFAULT_CONFIG_DIR = Path.home() / ".jarvis"
DEFAULT_STOP_WORDS = ["bas", "stop listening", "ruko", "ab mat suno", "bye"]
SECRET_CONFIG_FIELDS = (
    "gemini_api_key",
    "openai_compat_api_key",
    "anthropic_api_key",
    "openai_api_key",
    "nvidia_api_key",
)

MODEL_SPEED_MAP = {
    "fast": "gemini-4-hydrogen-low",
    "balanced": "gemini-4-hydrogen-medium",
    "deep": "gemini-4-hydrogen-high",
}


@dataclass
class JarvisConfig:
    """Runtime settings persisted under ~/.jarvis/config.json."""

    user_title: str = "sir"
    llm_provider: str = "auto"  # "auto", "antigravity", "claude_code", "codex", "gemini_api", "anthropic_api", "openai_api", "nvidia_nim", "openai_compat", "ollama"
    antigravity_model: str = "gemini-4-hydrogen-low"
    model_speed: str = "fast"  # "fast", "balanced", "deep"
    agy_path: str = ""
    claude_path: str = ""
    claude_model: str = ""
    codex_path: str = ""
    codex_model: str = ""
    gemini_api_key: str = ""
    gemini_api_model: str = "gemini-2.5-flash"
    anthropic_api_key: str = ""
    anthropic_api_model: str = "claude-sonnet-4-20250514"
    openai_api_key: str = ""
    openai_api_model: str = "gpt-4.1-mini"
    nvidia_api_key: str = ""
    nvidia_api_model: str = "meta/llama-3.3-70b-instruct"
    live_model: str = "gemini-4-live"
    live_voice: str = "Charon"
    ollama_url: str = "http://127.0.0.1:11434"
    openai_compat_url: str = "http://127.0.0.1:8082/v1"
    openai_compat_api_key: str = ""
    fallback_on_quota: bool = True
    fallback_provider: str = "auto"
    fallback_model: str = ""
    antigravity_cooldown_seconds: int = 300
    model: str = "qwen3.5:2b"
    whisper_model: str = "base.en"
    tts_engine: str = "neural"  # "caramel", "neural" (edge-tts), or "system" (macOS say)
    caramel_voice: str = "caramel-2-male"
    caramel_tone: str = "auto"  # "auto", "normal", "thinking", "happy", "excited", "serious", "shout"
    caramel_steps: int = 7
    caramel_dir: str = ""
    neural_voice: str = "en-GB-OliverNeural"
    voice_name: str = "Daniel"
    voice_rate: int = 185
    greet_on_wake: bool = True
    brief_emails_on_wake: bool = True
    allow_mac_control: bool = True
    execution_mode: str = "full_auto"  # "full_auto", "ask_first", "read_only"
    watch_screen: bool = True
    live_stream_screen: bool = True
    stream_fps: float = 4.0
    gemini_live_vision: bool = False
    cursor_speed: str = "normal"  # "fast", "normal", "deliberate"
    click_offset_x: float = 0.0
    click_offset_y: float = 0.0
    cdp_url: str = "http://127.0.0.1:9222"
    browser_headless: bool = False
    hotkey: str = "return+space"
    hold_to_talk: bool = True
    circle_hotkey: str = "control+option+c"
    hands_quiet_seconds: float = 1.5
    memory_token_budget: int = 250
    ledger_enabled: bool = True
    ledger_retention_days: int = 30
    stop_words: list[str] = field(default_factory=lambda: list(DEFAULT_STOP_WORDS))
    session_idle_reset_seconds: int = 90
    use_keychain: bool = True
    setup_completed: bool = False
    enable_uk_legal: bool = False
    show_dock_icon: bool = False
    show_orb: bool = True
    orb_mode: str = "always"  # "always", "active", "hidden"
    orb_pos: list[float] | None = None
    wake_word_enabled: bool = False
    speaker_verification_enabled: bool = True
    speaker_similarity_threshold: float = 0.78
    wake_cooldown_seconds: int = 60
    silence_duration_seconds: float = 1.2
    max_record_seconds: float = 20.0
    listen_timeout_seconds: float = 5.0
    max_history_turns: int = 12
    config_dir: str = field(default_factory=lambda: str(DEFAULT_CONFIG_DIR))

    @property
    def dir_path(self) -> Path:
        return Path(self.config_dir).expanduser()

    @property
    def config_file(self) -> Path:
        return self.dir_path / "config.json"

    @property
    def credentials_file(self) -> Path:
        return self.dir_path / "credentials.json"

    @property
    def token_file(self) -> Path:
        return self.dir_path / "token.json"

    @property
    def memory_file(self) -> Path:
        return self.dir_path / "memory.json"

    @property
    def instructions_file(self) -> Path:
        return self.dir_path / "instructions.txt"

    @property
    def log_file(self) -> Path:
        return self.dir_path / "jarvis.log"

    @property
    def ledger_dir(self) -> Path:
        return self.dir_path / "ledger"

    @property
    def voice_profile_file(self) -> Path:
        return self.dir_path / "voice_profile.json"

    @property
    def voice_preview_dir(self) -> Path:
        return self.dir_path / "voice_previews"

    @property
    def workflows_file(self) -> Path:
        return self.dir_path / "workflows.json"

    def resolved_gemini_api_key(self) -> str:
        if self.gemini_api_key.strip():
            return self.gemini_api_key.strip()
        if self.use_keychain:
            stored = get_secret("gemini_api_key")
            if stored:
                return stored
        return os.environ.get("GEMINI_API_KEY", "").strip()

    def resolved_openai_compat_api_key(self) -> str:
        if self.openai_compat_api_key.strip():
            return self.openai_compat_api_key.strip()
        if self.use_keychain:
            stored = get_secret("openai_compat_api_key")
            if stored:
                return stored
        return os.environ.get("OPENAI_API_KEY", "").strip()

    def resolved_anthropic_api_key(self) -> str:
        if self.anthropic_api_key.strip():
            return self.anthropic_api_key.strip()
        if self.use_keychain:
            stored = get_secret("anthropic_api_key")
            if stored:
                return stored
        return os.environ.get("ANTHROPIC_API_KEY", "").strip()

    def resolved_openai_api_key(self) -> str:
        if self.openai_api_key.strip():
            return self.openai_api_key.strip()
        if self.use_keychain:
            stored = get_secret("openai_api_key")
            if stored:
                return stored
        return os.environ.get("OPENAI_API_KEY", "").strip()

    def resolved_nvidia_api_key(self) -> str:
        if self.nvidia_api_key.strip():
            return self.nvidia_api_key.strip()
        if self.use_keychain:
            stored = get_secret("nvidia_api_key")
            if stored:
                return stored
        return os.environ.get("NVIDIA_API_KEY", "").strip()

    def resolved_orb_mode(self) -> str:
        mode = (self.orb_mode or "").strip().lower()
        if mode in ("always", "active", "hidden"):
            if not self.show_orb and mode == "always":
                return "hidden"
            return mode
        return "always" if self.show_orb else "hidden"

    def resolved_antigravity_model(self) -> str:
        if self.antigravity_model.startswith(("gemini-4-neon", "gemini-4-carbon")):
            return self.antigravity_model
        if self.model_speed in MODEL_SPEED_MAP:
            return MODEL_SPEED_MAP[self.model_speed]
        return self.antigravity_model

    def resolved_fallback_llm_provider(self) -> str:
        if self.llm_provider in ("ollama", "openai_compat"):
            return self.llm_provider
        if self.fallback_provider in ("ollama", "openai_compat", "auto"):
            return self.fallback_provider
        return "auto"


def load_config(config_dir: Path | None = None) -> JarvisConfig:
    """Load configuration from disk, creating defaults if absent."""
    base_dir = (config_dir or DEFAULT_CONFIG_DIR).expanduser()
    base_dir.mkdir(parents=True, exist_ok=True)
    cfg = JarvisConfig(config_dir=str(base_dir))
    if cfg.config_file.exists():
        try:
            raw = json.loads(cfg.config_file.read_text(encoding="utf-8"))
            for key, value in raw.items():
                if hasattr(cfg, key) and key != "config_dir":
                    setattr(cfg, key, value)
        except (OSError, json.JSONDecodeError):
            pass
    else:
        save_config(cfg)
    return cfg


def save_config(cfg: JarvisConfig, store_secrets_in_keychain: bool | None = None) -> None:
    """Persist configuration to ~/.jarvis/config.json, keeping API keys in Keychain when enabled."""
    cfg.dir_path.mkdir(parents=True, exist_ok=True)
    data = asdict(cfg)
    data.pop("config_dir", None)
    use_kc = store_secrets_in_keychain
    if use_kc is None:
        use_kc = cfg.use_keychain and (cfg.dir_path.resolve() == DEFAULT_CONFIG_DIR.resolve())
    if use_kc:
        for field_name in SECRET_CONFIG_FIELDS:
            val = str(data.get(field_name, "") or "").strip()
            if val and set_secret(field_name, val):
                data[field_name] = ""
    cfg.config_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
