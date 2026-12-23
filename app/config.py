"""Configuration management for local JSON storage."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path


APP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = APP_ROOT / "config.json"

VALID_TRANSLATION_MODES = ("ai", "argos", "ollama")
VALID_OFFLINE_LOOKUP_MODES = ("ollama", "argos")


@dataclass
class AppConfig:
    # Online AI settings
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"

    # Translation & offline mode settings
    translation_mode: str = "ai"  # "ai" | "argos" | "ollama"
    auto_fallback_enabled: bool = True  # Fallback to Scheme B (Ollama) when AI fails
    offline_lookup_mode: str = "ollama"  # "ollama" | "argos"

    # Scheme B: Local Ollama settings (single 1.9GB model qwen2.5:3b by default)
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "qwen2.5:3b"

    # Scheme A: Local Argos Translate model directory
    argos_model_dir: str = "models/argos"

    # Offline TTS: Kokoro-82M ONNX American English voice settings
    tts_model_dir: str = "models/tts"
    tts_voice: str = "af_heart"
    tts_speed: float = 1.0

    # Offline ASR: Shared faster-whisper + Silero VAD (Path A loopback video & Path B microphone)
    asr_model_dir: str = "models/asr"
    asr_model_size: str = "auto"   # "auto" | "tiny.en" | "base.en" | "small.en" | "medium.en"
    asr_device: str = "auto"       # "auto" | "cuda" | "cpu"
    asr_vad_threshold: float = 0.45
    asr_silence_ms: int = 600
    asr_auto_translate: bool = False

    # Global interaction settings
    hotkey: str = "alt+space"
    selection_enabled: bool = True
    drag_threshold: int = 10


class ConfigManager:
    """Loads and persists application configuration in config.json."""

    def __init__(self, config_path: Path | str = DEFAULT_CONFIG_PATH) -> None:
        self.config_path = Path(config_path)
        self._config = AppConfig()
        self.load()

    @property
    def config(self) -> AppConfig:
        return self._config

    def load(self) -> AppConfig:
        """Load config from disk, creating a default file if missing."""
        if not self.config_path.exists():
            self._config = AppConfig()
            self.save()
            return self._config

        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raw = {}
        except (OSError, json.JSONDecodeError):
            raw = {}

        defaults = asdict(AppConfig())

        t_mode = str(raw.get("translation_mode", defaults["translation_mode"])).strip().lower()
        if t_mode not in VALID_TRANSLATION_MODES:
            t_mode = defaults["translation_mode"]

        lookup_mode = str(raw.get("offline_lookup_mode", defaults["offline_lookup_mode"])).strip().lower()
        if lookup_mode not in VALID_OFFLINE_LOOKUP_MODES:
            lookup_mode = defaults["offline_lookup_mode"]

        merged = {
            "api_key": str(raw.get("api_key", defaults["api_key"])).strip(),
            "base_url": str(raw.get("base_url", defaults["base_url"])).strip() or defaults["base_url"],
            "model": str(raw.get("model", defaults["model"])).strip() or defaults["model"],
            "translation_mode": t_mode,
            "auto_fallback_enabled": bool(raw.get("auto_fallback_enabled", defaults["auto_fallback_enabled"])),
            "offline_lookup_mode": lookup_mode,
            "ollama_base_url": str(raw.get("ollama_base_url", defaults["ollama_base_url"])).strip()
            or defaults["ollama_base_url"],
            "ollama_model": str(raw.get("ollama_model", defaults["ollama_model"])).strip()
            or defaults["ollama_model"],
            "argos_model_dir": str(raw.get("argos_model_dir", defaults["argos_model_dir"])).strip()
            or defaults["argos_model_dir"],
            "tts_model_dir": str(raw.get("tts_model_dir", defaults["tts_model_dir"])).strip()
            or defaults["tts_model_dir"],
            "tts_voice": str(raw.get("tts_voice", defaults["tts_voice"])).strip() or defaults["tts_voice"],
            "tts_speed": self._parse_tts_speed(raw.get("tts_speed", defaults["tts_speed"])),
            "asr_model_dir": str(raw.get("asr_model_dir", defaults["asr_model_dir"])).strip()
            or defaults["asr_model_dir"],
            "asr_model_size": str(raw.get("asr_model_size", defaults["asr_model_size"])).strip()
            or defaults["asr_model_size"],
            "asr_device": str(raw.get("asr_device", defaults["asr_device"])).strip().lower()
            or defaults["asr_device"],
            "asr_vad_threshold": self._parse_float_clamped(
                raw.get("asr_vad_threshold", defaults["asr_vad_threshold"]), 0.15, 0.85, 0.45
            ),
            "asr_silence_ms": self._parse_int_clamped(
                raw.get("asr_silence_ms", defaults["asr_silence_ms"]), 300, 2000, 600
            ),
            "asr_auto_translate": bool(raw.get("asr_auto_translate", defaults["asr_auto_translate"])),
            "hotkey": str(raw.get("hotkey", defaults["hotkey"])).strip() or defaults["hotkey"],
            "selection_enabled": bool(raw.get("selection_enabled", defaults["selection_enabled"])),
            "drag_threshold": self._parse_threshold(raw.get("drag_threshold", defaults["drag_threshold"])),
        }
        self._config = AppConfig(**merged)
        return self._config

    def save(self, config: AppConfig | None = None) -> None:
        """Persist configuration atomically to config.json."""
        if config is not None:
            self._config = config

        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.config_path.with_suffix(".json.tmp")
        payload = json.dumps(asdict(self._config), ensure_ascii=False, indent=2)
        tmp_path.write_text(payload + "\n", encoding="utf-8")
        os.replace(tmp_path, self.config_path)

    def update(self, **kwargs) -> AppConfig:
        """Update specific fields and save immediately."""
        data = asdict(self._config)
        for key, value in kwargs.items():
            if key in data:
                data[key] = value
        self._config = AppConfig(**data)
        self.save()
        return self._config

    @staticmethod
    def _parse_threshold(value: object) -> int:
        try:
            parsed = int(value)  # type: ignore[arg-type]
            return max(3, min(parsed, 200))
        except (TypeError, ValueError):
            return 10

    @staticmethod
    def _parse_tts_speed(value: object) -> float:
        try:
            parsed = float(value)  # type: ignore[arg-type]
            return round(max(0.5, min(parsed, 2.0)), 2)
        except (TypeError, ValueError):
            return 1.0

    @staticmethod
    def _parse_float_clamped(value: object, lo: float, hi: float, default: float) -> float:
        try:
            parsed = float(value)  # type: ignore[arg-type]
            return round(max(lo, min(parsed, hi)), 2)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _parse_int_clamped(value: object, lo: int, hi: int, default: int) -> int:
        try:
            parsed = int(value)  # type: ignore[arg-type]
            return max(lo, min(parsed, hi))
        except (TypeError, ValueError):
            return default
