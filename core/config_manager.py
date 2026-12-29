"""Strict, fully-defaulted runtime configuration for Hero.

Every key has a fallback default so a fresh installation boots without a
config file. ``config.json`` next to ``main.py`` overrides defaults, and the
``GEMINI_API_KEY`` environment variable overrides the file-based API key
(without ever being persisted back to disk).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("HERO_DATA_DIR", str(Path.home() / ".hero")))


class _Section(BaseModel):
    model_config = ConfigDict(extra="ignore", validate_default=True)


class UIConfig(_Section):
    hotkey: str = "ctrl+space"
    width: int = Field(default=760, ge=420, le=1600)
    max_height: int = Field(default=600, ge=220, le=1400)
    dock_side: str = Field(default="center", pattern="^(center|right)$")
    dock_width_ratio: float = Field(default=0.29, ge=0.20, le=0.50)
    dock_top_offset: int = Field(default=42, ge=0, le=200)
    auto_hide: bool = True
    fade_ms: int = Field(default=140, ge=0, le=1000)
    background: str = "#16161e"
    border: str = "#292e42"
    accent: str = "#7aa2f7"
    gradient_enabled: bool = True
    accent_end: str = "#7c5cff"
    notch_grad_enabled: bool = True
    notch_grad_start: str = "#0b1224"
    notch_grad_end: str = "#1a1438"
    text: str = "#c0caf5"
    muted_text: str = "#565f89"
    text_scale: float = Field(default=1.0, ge=0.8, le=2.0)
    bg_image: str = ""
    bg_image_opacity: float = Field(default=0.35, ge=0.0, le=1.0)
    startup_text_opacity: float = Field(default=0.78, ge=0.1, le=1.0)
    manual_window: bool = False
    opacity: float = Field(default=1.0, ge=0.3, le=1.0)
    manual_x: int = Field(default=0, ge=0, le=10000)
    manual_y: int = Field(default=0, ge=0, le=10000)
    manual_width: int = Field(default=0, ge=0, le=4000)
    manual_height: int = Field(default=0, ge=0, le=4000)
    notch_x: int = Field(default=-1, ge=-1, le=10000)
    notch_y: int = Field(default=-1, ge=-1, le=10000)


class GeminiConfig(_Section):
    api_key: str = ""
    model: str = "gemini-3.6-flash"
    fallback_models: list[str] = Field(
        default_factory=lambda: [
            "gemini-3.7-flash",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
        ]
    )
    stream_retries: int = Field(default=2, ge=0, le=5)
    # Gemini 3.x rejects thinking_budget=0 (HTTP 400 INVALID_ARGUMENT) and
    # "minimal" on some models; "none" sends no thinking config at all, which
    # is both the fastest and the most compatible option.
    thinking_level: str = Field(default="none", pattern="^(none|minimal|low|medium|high)$")
    retry_backoff: float = Field(default=1.5, gt=0)
    model_hop_delay: float = Field(default=0.8, ge=0)
    request_timeout: float = Field(default=60.0, gt=0)
    max_tool_rounds: int = Field(default=12, ge=1, le=25)


class OllamaConfig(_Section):
    enabled: bool = True
    host: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:1.5b"
    fallback_models: list[str] = Field(
        default_factory=lambda: ["qwen2.5:1.5b", "gemma2:2b"]
    )
    request_timeout: float = Field(default=120.0, gt=0)
    keep_alive: str = "10m"


class CompatAIConfig(_Section):
    enabled: bool = False
    base_url: str = "https://openrouter.ai/api/v1"
    api_key: str = ""
    model: str = "openai/gpt-4o-mini"
    request_timeout: float = Field(default=60.0, gt=0)


class VoiceConfig(_Section):
    enabled: bool = True
    push_to_talk_hotkey: str = "ctrl+shift+v"
    # Legacy local-model fields are kept for config compatibility only.
    whisper_model: str = "base.en"
    compute_type: str = "int8"
    recognition_backend: str = Field(default="gemini", pattern="^gemini$")
    # Dedicated fast voice-to-text AI engine (independent of chat model).
    stt_provider: str = Field(default="auto", pattern="^(auto|groq|gemini_fast|openai_compat)$")
    stt_api_key: str = ""
    stt_model: str = "whisper-large-v3-turbo"
    stt_base_url: str = "https://api.groq.com/openai/v1"
    language: str = Field(default="auto", min_length=1, max_length=64)
    input_device: str = Field(default="", max_length=256)
    wake_word_enabled: bool = False  # opt-in only; a saved flag never auto-listens at startup
    wake_phrase: str = Field(default="hey hero", min_length=2, max_length=64)
    wake_language: str = Field(default="en-US", pattern=r"^[a-z]{2,3}-[A-Z]{2}$")
    wake_confidence: float = Field(default=0.85, ge=0.1, le=1.0)
    sample_rate: int = Field(default=16000, ge=8000, le=48000)
    min_record_seconds: float = Field(default=0.35, ge=0.05, le=2)
    max_record_seconds: float = Field(default=30, ge=3, le=45)
    silence_seconds: float = Field(default=1.5, ge=0.4, le=10)
    no_speech_timeout: float = Field(default=6, ge=2, le=15)
    speech_threshold: float = Field(default=0.015, ge=0.002, le=0.25)
    transcription_timeout: float = Field(default=25, ge=5, le=60)
    auto_submit: bool = False  # review-first: transcripts wait for Send unless explicitly enabled
    tts_enabled: bool = False
    tts_voice: str = "en-US-ChristopherNeural"
    tts_rate: str = Field(default="+0%", pattern=r"^[+-]\d{1,2}%$")
    offline_tts_fallback: bool = False


class MemoryConfig(_Section):
    enabled: bool = True
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_backend: str = Field(default="onnx", pattern="^(onnx|sbert|auto|off)$")
    recall_top_k: int = Field(default=4, ge=0, le=20)
    max_history_messages: int = Field(default=40, ge=4, le=500)


class ToolsConfig(_Section):
    command_timeout: float = Field(default=30.0, gt=0)
    confirm_mutating_commands: bool = False
    search_roots: list[str] = Field(default_factory=list)
    max_index_files: int = Field(default=60000, ge=100)
    max_search_results: int = Field(default=20, ge=1, le=200)
    tesseract_cmd: str = ""


class FeaturesConfig(_Section):
    clipboard_history: bool = True
    custom_macros: bool = True
    timer_header_pill: bool = True
    snip_explain: bool = True
    doc_reader: bool = True
    arduino_helper: bool = True
    live_talk: bool = False
    autostart_windows: bool = True
    confirm_before_typing: bool = False
    idle_memory_unload: bool = True
    offline_math: bool = True
    clipboard_ai: bool = True
    doc_auto_extract: bool = True
    smart_alerts: bool = True
    safety_guards: bool = False
    mini_orb: bool = False
    skydive_overlay: bool = False
    notch_island: bool = True
    dictate_to_app: bool = False
    live_apps_dot: bool = True
    combine_ai: bool = True
    self_training: bool = True


class ConfigModel(_Section):
    """Root validated configuration object."""

    ui: UIConfig = Field(default_factory=UIConfig)
    gemini: GeminiConfig = Field(default_factory=GeminiConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    compat: CompatAIConfig = Field(default_factory=CompatAIConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    features: FeaturesConfig = Field(default_factory=FeaturesConfig)


class ConfigManager:
    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            env_path = os.environ.get("HERO_CONFIG", "").strip()
            path = Path(env_path) if env_path else PROJECT_ROOT / "config.json"
        self.path = Path(path)
        self._env_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        self.config = self._load()

    def _load(self) -> ConfigModel:
        raw: dict = {}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
                else:
                    log.warning("config.json is not an object; using defaults")
            except (json.JSONDecodeError, OSError) as exc:
                log.warning("Could not read %s (%s); using defaults", self.path, exc)
        try:
            cfg = self._validate_lenient(raw)
        except Exception as exc:
            log.warning("Invalid config values (%s); falling back to defaults", exc)
            cfg = ConfigModel()
        if self._env_api_key:
            cfg.gemini.api_key = self._env_api_key
        if not self.path.exists():
            self._write(cfg)
        return cfg

    @staticmethod
    def _validate_lenient(raw: dict) -> ConfigModel:
        """Strict validation first; on failure, salvage valid keys per-field."""
        try:
            return ConfigModel.model_validate(raw)
        except ValidationError:
            log.warning("config.json has invalid values; recovering valid keys")
        recovered: dict = {}
        for section in ConfigModel.model_fields:
            value = raw.get(section)
            if not isinstance(value, dict):
                continue
            try:
                ConfigModel.model_validate({section: value})
                recovered[section] = value
                continue
            except ValidationError:
                pass
            good: dict = {}
            for field_name, field_value in value.items():
                try:
                    ConfigModel.model_validate({section: {field_name: field_value}})
                    good[field_name] = field_value
                except ValidationError:
                    log.warning(
                        "Ignoring invalid config key %s.%s=%r",
                        section, field_name, field_value,
                    )
            recovered[section] = good
        return ConfigModel.model_validate(recovered)

    def save(self) -> None:
        self._write(self.config)

    def _write(self, cfg: ConfigModel) -> None:
        data = cfg.model_dump()
        if self._env_api_key:
            data["gemini"]["api_key"] = ""
        try:
            self.path.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            log.warning("Could not write config to %s: %s", self.path, exc)

    @staticmethod
    def data_dir() -> Path:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return DATA_DIR