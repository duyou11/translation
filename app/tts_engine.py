"""Lazy-loaded pure-offline Kokoro-82M (ONNX) American English TTS engine and Qt playback manager."""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
import threading
import wave
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, QThread, QTimer, Signal

from app.config import APP_ROOT, AppConfig

if sys.platform == "win32":
    import winsound
else:
    winsound = None  # type: ignore[assignment]


KOKORO_VOICES: list[tuple[str, str]] = [
    ("af_heart", "美语女声 · Heart（温暖自然 · 推荐）"),
    ("af_bella", "美语女声 · Bella（清亮地道）"),
    ("af_nicole", "美语女声 · Nicole（柔和清晰）"),
    ("am_michael", "美语男声 · Michael（沉稳自然）"),
    ("am_adam", "美语男声 · Adam（饱满磁性）"),
]

KOKORO_SPEEDS: list[tuple[float, str]] = [
    (0.75, "0.75x（慢速跟读）"),
    (0.90, "0.90x（偏慢清晰）"),
    (1.00, "1.00x（标准美语）"),
    (1.15, "1.15x（稍快自然）"),
]

_MODEL_CANDIDATES = (
    "kokoro-v1.0.int8.onnx",
    "kokoro-v1.0.onnx",
    "model_quantized.onnx",
    "model.onnx",
)

_VOICES_CANDIDATES = (
    "voices-v1.0.bin",
    "voices.bin",
)


def _clean_text_for_tts(text: str) -> str:
    """Normalize text for smooth American English pronunciation."""
    cleaned = text.strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    # Replace decorative dashes/bullets that read awkwardly
    cleaned = cleaned.replace("—", ", ").replace("–", ", ")
    return cleaned.strip()


def _samples_to_wav_bytes(samples: np.ndarray, sample_rate: int) -> tuple[bytes, int]:
    """Encode float32 mono samples into 16-bit PCM WAV bytes in memory and return (wav_bytes, duration_ms)."""
    arr = np.asarray(samples, dtype=np.float32).ravel()
    if arr.size == 0:
        return b"", 0
    clipped = np.clip(arr, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm16.tobytes())

    duration_ms = max(120, int(round((pcm16.size / float(sample_rate)) * 1000.0)))
    return buf.getvalue(), duration_ms


class KokoroTTSEngine:
    """Thread-safe lazy singleton for offline Kokoro-82M ONNX synthesis with LRU audio cache."""

    _lock = threading.Lock()
    _synth_lock = threading.Lock()
    _kokoro: Any = None
    _loaded_dir: Path | None = None
    _cache: OrderedDict[tuple[str, str, float], tuple[bytes, int]] = OrderedDict()
    _CACHE_LIMIT = 48

    @classmethod
    def resolve_model_dir(cls, config: AppConfig) -> Path:
        raw = Path(config.tts_model_dir)
        if not raw.is_absolute():
            raw = APP_ROOT / raw
        return raw

    @classmethod
    def find_model_files(cls, config: AppConfig) -> tuple[Path | None, Path | None]:
        model_dir = cls.resolve_model_dir(config)
        if not model_dir.exists():
            return None, None
        model_path = next((model_dir / name for name in _MODEL_CANDIDATES if (model_dir / name).is_file()), None)
        if model_path is None:
            onnx_files = sorted(model_dir.glob("*.onnx"))
            model_path = onnx_files[0] if onnx_files else None
        voices_path = next((model_dir / name for name in _VOICES_CANDIDATES if (model_dir / name).is_file()), None)
        return model_path, voices_path

    @classmethod
    def _ensure_loaded(cls, config: AppConfig) -> Any:
        model_dir = cls.resolve_model_dir(config)
        if cls._kokoro is not None and cls._loaded_dir == model_dir:
            return cls._kokoro

        with cls._lock:
            if cls._kokoro is not None and cls._loaded_dir == model_dir:
                return cls._kokoro

            try:
                from kokoro_onnx import Kokoro
            except ImportError as exc:
                raise RuntimeError(
                    "尚未安装离线语音库 kokoro-onnx。\n"
                    "请在 translation 环境中运行：pip install kokoro-onnx"
                ) from exc

            model_path, voices_path = cls.find_model_files(config)
            if model_path is None or voices_path is None:
                raise RuntimeError(
                    f"未检测到 Kokoro-82M 离线语音模型文件。\n"
                    f"请确认以下目录包含 kokoro-v1.0.int8.onnx 与 voices-v1.0.bin：\n{model_dir}"
                )

            cls._kokoro = Kokoro(str(model_path), str(voices_path))
            cls._loaded_dir = model_dir
            return cls._kokoro

    @classmethod
    def synthesize_wav(
        cls,
        text: str,
        config: AppConfig,
        voice_override: str | None = None,
        speed_override: float | None = None,
    ) -> tuple[bytes, int]:
        """Synthesize American English speech to in-memory WAV bytes and duration in ms."""
        clean_text = _clean_text_for_tts(text)
        if not clean_text:
            raise ValueError("没有可朗读的英文内容。")

        voice = (voice_override or config.tts_voice or "af_heart").strip()
        speed = float(speed_override if speed_override is not None else config.tts_speed)
        speed = max(0.5, min(2.0, round(speed, 2)))

        cache_key = (clean_text, voice, speed)
        with cls._lock:
            cached = cls._cache.get(cache_key)
            if cached is not None:
                cls._cache.move_to_end(cache_key)
                return cached

        kokoro = cls._ensure_loaded(config)
        available = set(kokoro.get_voices()) if hasattr(kokoro, "get_voices") else set()
        effective_voice = voice if (not available or voice in available) else next(iter(available), "af_heart")

        with cls._synth_lock:
            samples, sample_rate = kokoro.create(
                clean_text,
                voice=effective_voice,
                speed=speed,
                lang="en-us",
            )

        wav_bytes, duration_ms = _samples_to_wav_bytes(samples, int(sample_rate))
        if not wav_bytes:
            raise RuntimeError("语音合成未生成有效音频。")

        with cls._lock:
            cls._cache[cache_key] = (wav_bytes, duration_ms)
            cls._cache.move_to_end(cache_key)
            while len(cls._cache) > cls._CACHE_LIMIT:
                cls._cache.popitem(last=False)

        return wav_bytes, duration_ms


class _TTSSynthesisWorker(QThread):
    """Background synthesis thread so UI never stutters during first load or long sentence generation."""

    synthesized = Signal(bytes, int)
    failed = Signal(str)

    def __init__(
        self,
        text: str,
        config: AppConfig,
        voice_override: str | None = None,
        speed_override: float | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._text = text
        self._config = config
        self._voice_override = voice_override
        self._speed_override = speed_override
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            wav_bytes, duration_ms = KokoroTTSEngine.synthesize_wav(
                self._text,
                self._config,
                voice_override=self._voice_override,
                speed_override=self._speed_override,
            )
            if not self._cancelled:
                self.synthesized.emit(wav_bytes, duration_ms)
        except Exception as exc:
            if not self._cancelled:
                self.failed.emit(str(exc))


class TTSPlayer(QObject):
    """Centralized single-stream audio player coordinating Kokoro synthesis & Windows WAV playback."""

    playback_loading = Signal(str)  # owner_id
    playback_started = Signal(str)  # owner_id
    playback_finished = Signal(str)  # owner_id
    playback_error = Signal(str, str)  # (owner_id, message)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._active_owner: str = ""
        self._active_worker: _TTSSynthesisWorker | None = None
        self._temp_dir = Path(tempfile.gettempdir())
        self._temp_slot = 0
        self._temp_paths: list[Path] = [
            self._temp_dir / f"agy_kokoro_tts_{os.getpid()}_{i}.wav" for i in range(2)
        ]
        self._threads: set[QThread] = set()

        self._finish_timer = QTimer(self)
        self._finish_timer.setSingleShot(True)
        self._finish_timer.timeout.connect(self._on_playback_timer_done)

    @property
    def active_owner(self) -> str:
        return self._active_owner

    def toggle_speak(
        self,
        owner_id: str,
        text: str,
        config: AppConfig,
        voice_override: str | None = None,
        speed_override: float | None = None,
    ) -> None:
        """Start speaking for owner_id; if owner_id is already active, stop immediately."""
        if self._active_owner == owner_id:
            self.stop()
            return
        self.speak(owner_id, text, config, voice_override=voice_override, speed_override=speed_override)

    def speak(
        self,
        owner_id: str,
        text: str,
        config: AppConfig,
        voice_override: str | None = None,
        speed_override: float | None = None,
    ) -> None:
        self.stop()
        clean = _clean_text_for_tts(text)
        if not clean:
            return

        self._active_owner = owner_id
        self.playback_loading.emit(owner_id)

        worker = _TTSSynthesisWorker(
            clean,
            config,
            voice_override=voice_override,
            speed_override=speed_override,
            parent=self,
        )
        self._active_worker = worker
        self._threads.add(worker)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        worker.synthesized.connect(lambda wav, dur, w=worker, oid=owner_id: self._on_synthesized(w, oid, wav, dur))
        worker.failed.connect(lambda err, w=worker, oid=owner_id: self._on_failed(w, oid, err))
        worker.start()

    def stop(self) -> None:
        prev_owner = self._active_owner
        self._active_owner = ""
        self._finish_timer.stop()

        if self._active_worker is not None:
            self._active_worker.cancel()
            self._active_worker = None

        if winsound is not None:
            try:
                winsound.PlaySound(None, 0)
            except Exception:
                pass

        if prev_owner:
            self.playback_finished.emit(prev_owner)

    def stop_if_owner(self, owner_id: str) -> None:
        if self._active_owner == owner_id:
            self.stop()

    def shutdown(self) -> None:
        self.stop()
        for t in list(self._threads):
            if t.isRunning():
                t.wait(600)
        for p in self._temp_paths:
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass

    def _on_synthesized(self, worker: _TTSSynthesisWorker, owner_id: str, wav_bytes: bytes, duration_ms: int) -> None:
        if worker is not self._active_worker or self._active_owner != owner_id:
            return
        self._active_worker = None

        if winsound is None:
            self._active_owner = ""
            self.playback_error.emit(owner_id, "当前操作系统不支持内置音频播放。")
            return

        try:
            # Python's winsound forbids SND_MEMORY | SND_ASYNC; play asynchronously from a rotating temp WAV file
            wav_path = self._temp_paths[self._temp_slot]
            self._temp_slot = 1 - self._temp_slot
            wav_path.write_bytes(wav_bytes)
            winsound.PlaySound(
                str(wav_path),
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
            self.playback_started.emit(owner_id)
            self._finish_timer.start(duration_ms + 140)
        except Exception as exc:
            self._active_owner = ""
            self.playback_error.emit(owner_id, f"音频播放失败：{exc}")

    def _on_failed(self, worker: _TTSSynthesisWorker, owner_id: str, message: str) -> None:
        if worker is not self._active_worker or self._active_owner != owner_id:
            return
        self._active_worker = None
        self._active_owner = ""
        self.playback_error.emit(owner_id, message)

    def _on_playback_timer_done(self) -> None:
        owner = self._active_owner
        self._active_owner = ""
        if owner:
            self.playback_finished.emit(owner)

    def _cleanup_worker(self, worker: QThread) -> None:
        self._threads.discard(worker)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass
