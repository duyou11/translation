"""Shared offline ASR engine (faster-whisper + Silero VAD ONNX) with dual audio paths.

Path A (Live Streaming):
    - System audio (Windows WASAPI Loopback) OR Microphone input
    - Pre-roll 256ms + Silero VAD ONNX (zero PyTorch) + Partial/Final dual-speed decoding
    - Backpressure protection + WASAPI idle pause flush + max-segment overlap split

Path B (Turn-Based Microphone Utterance):
    - Click-to-speak / click-to-stop microphone capture via the same PyAudioWPatch backend
    - Tolerates natural learner thinking pauses without prematurely cutting off speech
    - Silero VAD start/end silence trimming + single high-accuracy Final pass via the shared model
"""

from __future__ import annotations

import collections
import math
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Deque, Iterator, List, Optional, Tuple

import numpy as np
from PySide6.QtCore import QObject, QThread, Signal

from app.config import APP_ROOT, AppConfig

# Disable hf_xet bridge to avoid SSL EOF disconnects behind China proxies
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

TARGET_SAMPLE_RATE = 16000
VAD_FRAME_SAMPLES = 512
VAD_CONTEXT_SAMPLES = 64

ASR_MODEL_CHOICES: tuple[tuple[str, str], ...] = (
    ("auto", "自动选择（CPU 用 base.en，NVIDIA 独显用 small.en）"),
    ("tiny.en", "tiny.en（极速轻量 · 约 75 MB）"),
    ("base.en", "base.en（CPU 均衡推荐 · 约 145 MB）"),
    ("small.en", "small.en（高精度推荐 · 约 460 MB）"),
    ("medium.en", "medium.en（超高精度 · 约 1.5 GB，推荐独显）"),
)

_MODELSCOPE_REPOS: dict[str, str] = {
    "tiny.en": "gpustack/faster-whisper-tiny.en",
    "tiny": "gpustack/faster-whisper-tiny",
    "base.en": "gpustack/faster-whisper-base.en",
    "base": "gpustack/faster-whisper-base",
    "small.en": "gpustack/faster-whisper-small.en",
    "small": "gpustack/faster-whisper-small",
    "medium.en": "gpustack/faster-whisper-medium.en",
    "medium": "gpustack/faster-whisper-medium",
    "large-v3": "gpustack/faster-whisper-large-v3",
}

_REQUIRED_WEIGHT_FILES = {
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.txt",
    "vocabulary.json",
}

_HALLUCINATION_EXACT = {
    "thank you.",
    "thank you",
    "thanks for watching.",
    "thanks for watching!",
    "thanks for watching",
    "thank you for watching.",
    "thank you for watching!",
    "thank you for watching",
    "please subscribe.",
    "subtitles by the amara.org community",
    "you",
    ".",
}


@dataclass(frozen=True)
class AudioDeviceInfo:
    index: int
    name: str
    sample_rate: int
    channels: int
    source_kind: str  # "loopback" | "mic"


@dataclass(frozen=True)
class ResolvedASRProfile:
    device: str
    compute_type: str
    model_size: str
    cuda_available: bool
    reason: str


@dataclass(frozen=True)
class TranscribeResult:
    text: str
    elapsed_sec: float
    audio_sec: float

    @property
    def rtf(self) -> float:
        return self.elapsed_sec / self.audio_sec if self.audio_sec > 0 else 0.0


def _import_pyaudio():
    try:
        import pyaudiowpatch as pyaudio

        return pyaudio
    except ImportError as exc:
        raise RuntimeError(
            "尚未安装音频采集库 PyAudioWPatch。\n"
            "请在当前环境中执行：python -m pip install PyAudioWPatch scipy faster-whisper"
        ) from exc


def _import_resample_poly():
    try:
        from scipy.signal import resample_poly

        return resample_poly
    except ImportError as exc:
        raise RuntimeError(
            "尚未安装音频重采样库 scipy。\n"
            "请在当前环境中执行：python -m pip install scipy"
        ) from exc


def find_default_loopback_device(pa) -> AudioDeviceInfo:
    """Locate Windows default speaker/headphone WASAPI Loopback device (Path A)."""
    try:
        loopback = pa.get_default_wasapi_loopback()
        return AudioDeviceInfo(
            index=int(loopback["index"]),
            name=str(loopback["name"]),
            sample_rate=int(loopback["defaultSampleRate"]),
            channels=max(1, int(loopback["maxInputChannels"])),
            source_kind="loopback",
        )
    except Exception:
        wasapi_info = pa.get_host_api_info_by_type(pa.paWASAPI if hasattr(pa, "paWASAPI") else 13)
        default_output_idx = wasapi_info["defaultOutputDevice"]
        default_output = pa.get_device_info_by_index(default_output_idx)

        for dev in pa.get_loopback_device_generator():
            if default_output["name"] in dev["name"]:
                return AudioDeviceInfo(
                    index=int(dev["index"]),
                    name=str(dev["name"]),
                    sample_rate=int(dev["defaultSampleRate"]),
                    channels=max(1, int(dev["maxInputChannels"])),
                    source_kind="loopback",
                )

        raise RuntimeError(
            "未找到可用的 Windows WASAPI Loopback 系统音频设备，请确认电脑已连接扬声器或耳机。"
        )


def find_default_mic_device(pa) -> AudioDeviceInfo:
    """Locate Windows default physical Microphone input device (Path B)."""
    # Prefer WASAPI default input device for low latency, then fallback to generic default input
    try:
        import pyaudiowpatch as pyaudio

        wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        mic_idx = int(wasapi_info.get("defaultInputDevice", -1))
        if mic_idx >= 0:
            dev = pa.get_device_info_by_index(mic_idx)
            if int(dev.get("maxInputChannels", 0)) > 0 and not dev.get("isLoopbackDevice", False):
                return AudioDeviceInfo(
                    index=int(dev["index"]),
                    name=str(dev["name"]),
                    sample_rate=int(dev["defaultSampleRate"]),
                    channels=min(2, max(1, int(dev["maxInputChannels"]))),
                    source_kind="mic",
                )
    except Exception:
        pass

    try:
        dev = pa.get_default_input_device_info()
        if int(dev.get("maxInputChannels", 0)) > 0:
            return AudioDeviceInfo(
                index=int(dev["index"]),
                name=str(dev["name"]),
                sample_rate=int(dev["defaultSampleRate"]),
                channels=min(2, max(1, int(dev["maxInputChannels"]))),
                source_kind="mic",
            )
    except Exception as exc:
        raise RuntimeError(
            f"未检测到可用的麦克风设备，请检查系统声音输入设置与麦克风权限。（{exc}）"
        ) from exc

    raise RuntimeError("未检测到可用的麦克风输入设备，请确认麦克风已连接并在 Windows 中启用。")


def preprocess_audio_chunk(
    raw_bytes: bytes,
    src_channels: int,
    src_rate: int,
    target_rate: int = TARGET_SAMPLE_RATE,
) -> np.ndarray:
    """Convert raw float32 PCM bytes into a 16kHz mono float32 array in [-1.0, 1.0]."""
    samples = np.frombuffer(raw_bytes, dtype=np.float32)
    if samples.size == 0:
        return np.empty(0, dtype=np.float32)

    if src_channels > 1:
        usable = (samples.size // src_channels) * src_channels
        if usable <= 0:
            return np.empty(0, dtype=np.float32)
        samples = samples[:usable].reshape(-1, src_channels).mean(axis=1)

    if src_rate != target_rate:
        resample_poly = _import_resample_poly()
        g = math.gcd(target_rate, src_rate)
        samples = resample_poly(samples, target_rate // g, src_rate // g).astype(np.float32, copy=False)
    else:
        samples = samples.astype(np.float32, copy=False)

    return np.clip(samples, -1.0, 1.0)


class AudioSourceCapturer:
    """Non-blocking PortAudio capturer supporting both WASAPI Loopback (video) and Microphone."""

    def __init__(
        self,
        audio_queue: "queue.Queue[np.ndarray]",
        source_kind: str = "loopback",
        chunk_duration_ms: int = 64,
        max_queue_chunks: int = 240,
    ) -> None:
        self.audio_queue = audio_queue
        self.source_kind = source_kind  # "loopback" | "mic"
        self.chunk_duration_ms = chunk_duration_ms
        self.max_queue_chunks = max_queue_chunks

        self._pa = None
        self._stream = None
        self.device_info: Optional[AudioDeviceInfo] = None
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> AudioDeviceInfo:
        if self._running and self.device_info is not None:
            return self.device_info

        pyaudio = _import_pyaudio()
        # Verify scipy is available before opening hardware audio stream
        _import_resample_poly()

        self._pa = pyaudio.PyAudio()
        try:
            if self.source_kind == "mic":
                self.device_info = find_default_mic_device(self._pa)
            else:
                self.device_info = find_default_loopback_device(self._pa)

            src_channels = self.device_info.channels
            src_rate = self.device_info.sample_rate
            frames_per_buffer = max(256, int(src_rate * self.chunk_duration_ms / 1000))

            def _callback(in_data: bytes, _frame_count: int, _time_info: dict, _status: int):
                if in_data and self._running:
                    mono_16k = preprocess_audio_chunk(
                        in_data,
                        src_channels=src_channels,
                        src_rate=src_rate,
                        target_rate=TARGET_SAMPLE_RATE,
                    )
                    if mono_16k.size > 0:
                        if self.audio_queue.qsize() >= self.max_queue_chunks:
                            try:
                                self.audio_queue.get_nowait()
                            except queue.Empty:
                                pass
                        self.audio_queue.put_nowait(mono_16k)
                return (None, pyaudio.paContinue)

            self._running = True
            self._stream = self._pa.open(
                format=pyaudio.paFloat32,
                channels=src_channels,
                rate=src_rate,
                input=True,
                input_device_index=self.device_info.index,
                frames_per_buffer=frames_per_buffer,
                stream_callback=_callback,
            )
            self._stream.start_stream()
            return self.device_info
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        self._running = False
        if self._stream is not None:
            try:
                if self._stream.is_active():
                    self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None


class StreamingSileroVAD:
    """Zero-PyTorch Silero VAD v6 (ONNX) streaming voice-activity detector bundled with faster-whisper."""

    def __init__(self, threshold: float = 0.45) -> None:
        self.threshold = threshold
        try:
            import onnxruntime
            from faster_whisper.utils import get_assets_path
        except ImportError as exc:
            raise RuntimeError(
                "尚未安装 faster-whisper / onnxruntime，无法启用 Silero VAD 静音检测。"
            ) from exc

        model_path = os.path.join(get_assets_path(), "silero_vad_v6.onnx")
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"未找到内置 Silero VAD 模型文件: {model_path}")

        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.log_severity_level = 4

        self.session = onnxruntime.InferenceSession(
            model_path,
            providers=["CPUExecutionProvider"],
            sess_options=opts,
        )
        self.reset_all()

    def reset_states(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(VAD_CONTEXT_SAMPLES, dtype=np.float32)
        self._triggered = False

    def reset_all(self) -> None:
        self._remainder = np.empty(0, dtype=np.float32)
        self.reset_states()

    def accept_waveform(self, chunk_16k: np.ndarray) -> Iterator[Tuple[np.ndarray, float, bool]]:
        if chunk_16k.size == 0:
            return

        buf = (
            np.concatenate([self._remainder, chunk_16k])
            if self._remainder.size > 0
            else chunk_16k
        )
        total = buf.size
        offset = 0
        neg_threshold = max(self.threshold - 0.15, 0.05)

        while offset + VAD_FRAME_SAMPLES <= total:
            frame = buf[offset : offset + VAD_FRAME_SAMPLES]
            offset += VAD_FRAME_SAMPLES

            model_in = np.concatenate([self._context, frame]).reshape(
                1, VAD_CONTEXT_SAMPLES + VAD_FRAME_SAMPLES
            )
            out, self._h, self._c = self.session.run(
                None,
                {"input": model_in, "h": self._h, "c": self._c},
            )
            self._context = frame[-VAD_CONTEXT_SAMPLES:].copy()

            prob = float(np.squeeze(out))
            if not self._triggered:
                if prob >= self.threshold:
                    self._triggered = True
            else:
                if prob < neg_threshold:
                    self._triggered = False

            yield frame, prob, self._triggered

        self._remainder = buf[offset:].copy()

    def trim_leading_trailing_silence(
        self,
        audio_16k: np.ndarray,
        pad_ms: int = 200,
    ) -> np.ndarray:
        """Trim dead silence & button-click noise from start/end of a recorded mic utterance."""
        if audio_16k.size < VAD_FRAME_SAMPLES * 2:
            return audio_16k

        self.reset_all()
        first_speech_frame: Optional[int] = None
        last_speech_frame: Optional[int] = None

        frame_idx = 0
        for _frame, prob, is_speech in self.accept_waveform(audio_16k):
            if is_speech or prob >= max(0.30, self.threshold - 0.10):
                if first_speech_frame is None:
                    first_speech_frame = frame_idx
                last_speech_frame = frame_idx
            frame_idx += 1

        if first_speech_frame is None or last_speech_frame is None:
            return np.empty(0, dtype=np.float32)

        pad_samples = int((pad_ms / 1000.0) * TARGET_SAMPLE_RATE)
        start = max(0, first_speech_frame * VAD_FRAME_SAMPLES - pad_samples)
        end = min(audio_16k.size, (last_speech_frame + 1) * VAD_FRAME_SAMPLES + pad_samples)
        return audio_16k[start:end]


def _detect_cuda_capability() -> Tuple[bool, set[str]]:
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return True, set(ctranslate2.get_supported_compute_types("cuda"))
    except Exception:
        pass
    return False, set()


def _resolve_asr_model_dir(config: AppConfig) -> Path:
    raw = Path(config.asr_model_dir or "models/asr")
    if not raw.is_absolute():
        raw = APP_ROOT / raw
    return raw


def resolve_asr_profile(config: AppConfig) -> ResolvedASRProfile:
    """Resolve optimal device/compute_type/model_size without loading PyTorch."""
    cuda_ok, cuda_types = _detect_cuda_capability()
    req_dev = (config.asr_device or "auto").strip().lower()

    if req_dev == "cuda":
        if cuda_ok:
            device = "cuda"
            reason = "手动指定 CUDA 独显"
        else:
            device = "cpu"
            reason = "未检测到 NVIDIA CUDA，已自动回退 CPU"
    elif req_dev == "cpu":
        device = "cpu"
        reason = "手动指定 CPU INT8 模式"
    else:
        if cuda_ok:
            device = "cuda"
            reason = "检测到 NVIDIA 独显，自动启用 CUDA 加速"
        else:
            device = "cpu"
            reason = "自动启用 CPU INT8 轻量化推理"

    if device == "cuda":
        if "float16" in cuda_types:
            compute_type = "float16"
        elif "int8_float16" in cuda_types:
            compute_type = "int8_float16"
        elif "int8" in cuda_types:
            compute_type = "int8"
        else:
            compute_type = "float32"
    else:
        compute_type = "int8"

    req_model = (config.asr_model_size or "auto").strip()
    if req_model and req_model != "auto":
        model_size = req_model
    else:
        # Prefer already-downloaded local small.en/base.en when available to avoid surprise downloads
        base_dir = _resolve_asr_model_dir(config)
        has_small = (base_dir / "small.en" / "model.bin").exists()
        has_base = (base_dir / "base.en" / "model.bin").exists()
        if device == "cuda":
            model_size = "small.en" if (has_small or not has_base) else "base.en"
        else:
            model_size = "base.en"

    return ResolvedASRProfile(
        device=device,
        compute_type=compute_type,
        model_size=model_size,
        cuda_available=cuda_ok,
        reason=reason,
    )


def _get_http_client_cls():
    try:
        import httpx

        return httpx.Client
    except ImportError:
        import httpx2

        return httpx2.Client


def _download_from_modelscope(
    size_or_id: str,
    local_dir: Path,
    emit: Callable[[str], None],
) -> bool:
    ms_repo = _MODELSCOPE_REPOS.get(size_or_id)
    if not ms_repo:
        return False

    client_cls = _get_http_client_cls()
    api_url = f"https://www.modelscope.cn/api/v1/models/{ms_repo}/repo/files"
    with client_cls(trust_env=False, follow_redirects=True, timeout=30.0) as client:
        resp = client.get(api_url)
        resp.raise_for_status()
        files_meta = resp.json().get("Data", {}).get("Files", [])
        targets = [
            f for f in files_meta
            if f.get("Type") == "blob" and f.get("Path") in _REQUIRED_WEIGHT_FILES
        ]
        if not any(f.get("Path") == "model.bin" for f in targets):
            return False

        for item in targets:
            rel_path = str(item["Path"])
            expected_size = int(item.get("Size") or 0)
            dest = local_dir / rel_path
            if dest.exists() and (expected_size <= 0 or dest.stat().st_size == expected_size):
                continue

            part_path = local_dir / f"{rel_path}.part"
            dl_url = f"https://www.modelscope.cn/models/{ms_repo}/resolve/master/{rel_path}"
            emit(f"首次使用正在下载语音模型 [{size_or_id}] -> {rel_path}...")

            downloaded = 0
            last_report_ts = 0.0
            with client.stream("GET", dl_url, timeout=60.0) as stream:
                stream.raise_for_status()
                total = int(stream.headers.get("Content-Length") or expected_size or 0)
                with open(part_path, "wb") as fp:
                    for chunk in stream.iter_bytes(chunk_size=262144):
                        if not chunk:
                            continue
                        fp.write(chunk)
                        downloaded += len(chunk)
                        now = time.perf_counter()
                        if total > 2_000_000 and (now - last_report_ts) >= 0.35:
                            pct = downloaded * 100.0 / total
                            emit(
                                f"正在下载语音模型 [{size_or_id}] (国内高速源): "
                                f"{pct:.0f}% ({downloaded / 1048576:.1f} / {total / 1048576:.1f} MB)"
                            )
                            last_report_ts = now

            if expected_size > 0 and part_path.stat().st_size != expected_size:
                part_path.unlink(missing_ok=True)
                raise RuntimeError(f"文件 {rel_path} 下载校验不一致")
            part_path.replace(dest)

    return (local_dir / "model.bin").exists()


def ensure_local_asr_model(
    size_or_id: str,
    models_root: Path,
    status_callback: Optional[Callable[[str], None]] = None,
) -> str:
    """Ensure faster-whisper model weights exist under models/asr/<model_size>/ (0 network when cached)."""
    emit = status_callback or (lambda _msg: None)
    from faster_whisper.utils import _MODELS

    direct_path = Path(size_or_id)
    if direct_path.is_dir() and (direct_path / "model.bin").exists():
        return str(direct_path)

    if re.match(r".*/.*", size_or_id):
        repo_id = size_or_id
        folder_name = size_or_id.replace("/", "--")
    else:
        repo_id = _MODELS.get(size_or_id)
        if repo_id is None:
            raise ValueError(f"不支持的语音模型 '{size_or_id}'，可选: {', '.join(_MODELS.keys())}")
        folder_name = size_or_id

    local_dir = models_root / folder_name
    model_bin = local_dir / "model.bin"
    config_json = local_dir / "config.json"

    if model_bin.exists() and config_json.exists() and model_bin.stat().st_size > 1_000_000:
        return str(local_dir)

    local_dir.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None

    # Channel 0: ModelScope fast direct mirror in China
    try:
        if _download_from_modelscope(size_or_id, local_dir, emit):
            return str(local_dir)
    except Exception as exc:
        last_err = exc

    # Fallback: hf-mirror / HuggingFace official
    import huggingface_hub

    allow_patterns = [
        "config.json",
        "preprocessor_config.json",
        "model.bin",
        "tokenizer.json",
        "vocabulary.*",
    ]
    for route_name, endpoint in (
        ("国内镜像 hf-mirror.com", "https://hf-mirror.com"),
        ("官方源 huggingface.co", "https://huggingface.co"),
    ):
        emit(f"首次使用正在下载语音模型 [{size_or_id}]（{route_name}）...")
        try:
            huggingface_hub.snapshot_download(
                repo_id=repo_id,
                local_dir=str(local_dir),
                allow_patterns=allow_patterns,
                endpoint=endpoint,
                max_workers=4,
            )
            if model_bin.exists() and model_bin.stat().st_size > 1_000_000:
                return str(local_dir)
        except Exception as exc:
            last_err = exc

    raise RuntimeError(f"语音模型 [{size_or_id}] 下载失败，请检查网络后重试（{last_err}）")


class SharedASREngine:
    """Thread-safe lazy singleton hosting a single faster-whisper model shared by Path A & Path B."""

    _load_lock = threading.Lock()
    _infer_lock = threading.Lock()
    _model = None
    _loaded_key: Optional[tuple[str, str, str, str]] = None
    _profile: Optional[ResolvedASRProfile] = None

    @classmethod
    def ensure_loaded(
        cls,
        config: AppConfig,
        status_callback: Optional[Callable[[str], None]] = None,
    ) -> ResolvedASRProfile:
        emit = status_callback or (lambda _msg: None)
        profile = resolve_asr_profile(config)
        models_root = _resolve_asr_model_dir(config)
        desired_key = (str(models_root), profile.model_size, profile.device, profile.compute_type)

        with cls._load_lock:
            if cls._model is not None and cls._loaded_key == desired_key and cls._profile is not None:
                return cls._profile

            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError(
                    "尚未安装语音识别引擎 faster-whisper。\n"
                    "请在当前环境中执行：python -m pip install PyAudioWPatch scipy faster-whisper"
                ) from exc

            local_model_dir = ensure_local_asr_model(profile.model_size, models_root, emit)
            cpu_threads = max(2, min(8, (os.cpu_count() or 4) - 1))
            emit(
                f"正在加载本地离线语音模型 [{profile.model_size}] "
                f"({profile.device.upper()} / {profile.compute_type})..."
            )

            try:
                model = WhisperModel(
                    local_model_dir,
                    device=profile.device,
                    compute_type=profile.compute_type,
                    cpu_threads=cpu_threads,
                    local_files_only=True,
                )
                # 0.5s silence warmup (also verifies CUDA DLLs on Windows)
                segs, _ = model.transcribe(
                    np.zeros(8000, dtype=np.float32),
                    language="en",
                    beam_size=1,
                    vad_filter=False,
                    without_timestamps=True,
                )
                list(segs)
            except Exception as exc:
                if profile.device == "cuda":
                    fb_size = "base.en" if config.asr_model_size == "auto" else profile.model_size
                    emit(f"CUDA 初始化失败 ({exc})，已自动降级为 CPU INT8 ({fb_size})...")
                    profile = ResolvedASRProfile(
                        device="cpu",
                        compute_type="int8",
                        model_size=fb_size,
                        cuda_available=False,
                        reason="CUDA 不可用，已回退至 CPU INT8",
                    )
                    fb_dir = ensure_local_asr_model(profile.model_size, models_root, emit)
                    model = WhisperModel(
                        fb_dir,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=cpu_threads,
                        local_files_only=True,
                    )
                    segs, _ = model.transcribe(
                        np.zeros(8000, dtype=np.float32),
                        language="en",
                        beam_size=1,
                        vad_filter=False,
                        without_timestamps=True,
                    )
                    list(segs)
                else:
                    raise

            cls._model = model
            cls._profile = profile
            cls._loaded_key = (
                str(models_root),
                profile.model_size,
                profile.device,
                profile.compute_type,
            )
            emit(
                f"语音模型就绪：{profile.model_size} | {profile.device.upper()} ({profile.compute_type})"
            )
            return profile

    @classmethod
    def transcribe(
        cls,
        audio_16k: np.ndarray,
        config: AppConfig,
        is_final: bool = True,
        beam_size: Optional[int] = None,
        status_callback: Optional[Callable[[str], None]] = None,
    ) -> TranscribeResult:
        audio_sec = float(audio_16k.size) / float(TARGET_SAMPLE_RATE)
        if audio_sec < 0.2:
            return TranscribeResult(text="", elapsed_sec=0.0, audio_sec=audio_sec)

        cls.ensure_loaded(config, status_callback=status_callback)
        assert cls._model is not None

        eff_beam = beam_size if beam_size is not None else (2 if is_final else 1)
        with cls._infer_lock:
            t0 = time.perf_counter()
            segments_gen, _ = cls._model.transcribe(
                audio_16k,
                language="en",
                beam_size=max(1, int(eff_beam)),
                vad_filter=False,
                condition_on_previous_text=False,
                without_timestamps=True,
                no_speech_threshold=0.6,
                log_prob_threshold=-1.0,
                compression_ratio_threshold=2.2,
            )
            pieces: list[str] = []
            for seg in segments_gen:
                if seg.no_speech_prob >= 0.75 and seg.avg_logprob < -0.9:
                    continue
                cleaned = seg.text.strip()
                if cleaned:
                    pieces.append(cleaned)
            elapsed = time.perf_counter() - t0

        full_text = " ".join(pieces).strip()
        if audio_sec < 1.6 and full_text.lower() in _HALLUCINATION_EXACT:
            full_text = ""

        return TranscribeResult(text=full_text, elapsed_sec=elapsed, audio_sec=audio_sec)

    @classmethod
    def check_status(cls, config: AppConfig) -> tuple[bool, str]:
        """Inspect dependencies, local models, and audio devices cleanly without heavy loading."""
        missing: list[str] = []
        for mod, pkg in (
            ("pyaudiowpatch", "PyAudioWPatch"),
            ("scipy", "scipy"),
            ("onnxruntime", "onnxruntime"),
            ("faster_whisper", "faster-whisper"),
        ):
            try:
                __import__(mod)
            except ImportError:
                missing.append(pkg)
        if missing:
            return False, f"缺少离线转写依赖：{', '.join(missing)}"

        profile = resolve_asr_profile(config)
        models_root = _resolve_asr_model_dir(config)
        local_models = sorted(
            p.parent.name for p in models_root.glob("*/model.bin") if p.stat().st_size > 1_000_000
        )
        local_info = f"已缓存模型：{', '.join(local_models)}" if local_models else "首次使用时将自动下载模型"
        return (
            True,
            f"ASR 引擎就绪（目标：{profile.model_size} · {profile.device.upper()}/{profile.compute_type}；{local_info}）",
        )


# ----------------------------------------------------------------------
# Path A: Live Streaming Transcription Session (Video Loopback OR Live Mic)
# ----------------------------------------------------------------------
class LiveTranscriptionSession(QObject):
    """Streaming dictation session powered by SharedASREngine + StreamingSileroVAD + AudioSourceCapturer."""

    caption_received = Signal(str, bool, dict)  # (text, is_final, meta)
    status_changed = Signal(str)
    level_changed = Signal(float, float)  # (rms, vad_prob)
    running_changed = Signal(bool)
    error_occurred = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._capturer: Optional[AudioSourceCapturer] = None
        self._config: Optional[AppConfig] = None
        self._source_kind: str = "loopback"

    @property
    def is_running(self) -> bool:
        return self._worker_thread is not None and self._worker_thread.is_alive()

    @property
    def source_kind(self) -> str:
        return self._source_kind

    def start(self, config: AppConfig, source_kind: str = "loopback") -> None:
        if self.is_running:
            return
        self._config = config
        self._source_kind = source_kind
        self._stop_event.clear()

        self._worker_thread = threading.Thread(
            target=self._run_loop,
            name=f"LiveASRWorker-{source_kind}",
            daemon=True,
        )
        self.running_changed.emit(True)
        self._worker_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._capturer is not None:
            self._capturer.stop()
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=3.0)
        self._worker_thread = None

    def _run_loop(self) -> None:
        assert self._config is not None
        cfg = self._config
        audio_queue: "queue.Queue[np.ndarray]" = queue.Queue()
        capturer = AudioSourceCapturer(audio_queue, source_kind=self._source_kind, chunk_duration_ms=64)
        self._capturer = capturer

        try:
            self.status_changed.emit("正在初始化 Silero VAD 与本地语音识别模型...")
            vad = StreamingSileroVAD(threshold=cfg.asr_vad_threshold)
            profile = SharedASREngine.ensure_loaded(
                cfg, status_callback=lambda msg: self.status_changed.emit(msg)
            )
            if self._stop_event.is_set():
                return
            dev = capturer.start()
            src_label = "麦克风" if self._source_kind == "mic" else "系统/视频音频"
            self.status_changed.emit(
                f"正在监听{src_label}：{dev.name} | {profile.model_size} ({profile.device.upper()} {profile.compute_type})"
            )
        except Exception as exc:
            capturer.stop()
            self._capturer = None
            self.error_occurred.emit(str(exc))
            self.status_changed.emit(f"启动失败：{exc}")
            self.running_changed.emit(False)
            return

        # 256ms pre-roll (8 * 512 samples) prevents swallowing initial consonants
        pre_roll_frames: Deque[np.ndarray] = collections.deque(maxlen=8)
        speech_chunks: List[np.ndarray] = []
        speech_samples = 0
        trailing_silence_samples = 0
        in_speech = False
        last_partial_done_ts = 0.0
        last_partial_text = ""

        # Mic live dictation benefits from a slightly gentler pause threshold than rapid video speech
        silence_ms = max(cfg.asr_silence_ms, 850) if self._source_kind == "mic" else cfg.asr_silence_ms
        silence_limit_samples = int((silence_ms / 1000.0) * TARGET_SAMPLE_RATE)
        max_segment_samples = int(8.5 * TARGET_SAMPLE_RATE)
        partial_interval_ms = 480.0

        def _commit_final(reason: str) -> None:
            nonlocal speech_chunks, speech_samples, trailing_silence_samples, in_speech, last_partial_text
            if not speech_chunks or speech_samples < int(0.25 * TARGET_SAMPLE_RATE):
                speech_chunks = []
                speech_samples = 0
                trailing_silence_samples = 0
                in_speech = False
                last_partial_text = ""
                vad.reset_states()
                return

            full_audio = np.concatenate(speech_chunks)
            trim_keep = max(
                int(0.3 * TARGET_SAMPLE_RATE),
                full_audio.size - max(0, trailing_silence_samples - int(0.2 * TARGET_SAMPLE_RATE)),
            )
            full_audio = full_audio[:trim_keep]

            res = SharedASREngine.transcribe(full_audio, cfg, is_final=True, beam_size=2)
            if res.text:
                self.caption_received.emit(
                    res.text,
                    True,
                    {
                        "rtf": res.rtf,
                        "duration": res.audio_sec,
                        "reason": reason,
                        "source": self._source_kind,
                    },
                )
            elif last_partial_text:
                self.caption_received.emit("", False, {"clear_partial": True})

            # Preserve 160ms overlap tail on max-duration splits to avoid chopping mid-word
            if reason == "max_duration" and full_audio.size >= VAD_FRAME_SAMPLES * 5:
                tail = full_audio[-VAD_FRAME_SAMPLES * 5 :]
                pre_roll_frames.clear()
                for idx in range(0, tail.size, VAD_FRAME_SAMPLES):
                    pre_roll_frames.append(tail[idx : idx + VAD_FRAME_SAMPLES])

            speech_chunks = []
            speech_samples = 0
            trailing_silence_samples = 0
            in_speech = False
            last_partial_text = ""
            vad.reset_states()

        try:
            while not self._stop_event.is_set():
                try:
                    chunk = audio_queue.get(timeout=0.1)
                except queue.Empty:
                    self.level_changed.emit(0.0, 0.0)
                    if in_speech:
                        trailing_silence_samples += int(0.1 * TARGET_SAMPLE_RATE)
                        if trailing_silence_samples >= silence_limit_samples:
                            _commit_final("wasapi_idle_pause")
                    continue

                for frame, prob, is_speech in vad.accept_waveform(chunk):
                    rms = float(np.sqrt(np.mean(frame * frame)))
                    self.level_changed.emit(rms, prob)

                    if not in_speech:
                        if is_speech:
                            in_speech = True
                            trailing_silence_samples = 0
                            speech_chunks = list(pre_roll_frames) + [frame]
                            speech_samples = sum(c.size for c in speech_chunks)
                            pre_roll_frames.clear()
                            last_partial_done_ts = time.perf_counter() - 0.15
                        else:
                            pre_roll_frames.append(frame)
                    else:
                        speech_chunks.append(frame)
                        speech_samples += frame.size
                        if is_speech:
                            trailing_silence_samples = 0
                        else:
                            trailing_silence_samples += frame.size

                        if trailing_silence_samples >= silence_limit_samples:
                            _commit_final("silence_endpoint")
                            continue

                        if speech_samples >= max_segment_samples:
                            _commit_final("max_duration")
                            continue

                if (
                    in_speech
                    and speech_samples >= int(0.4 * TARGET_SAMPLE_RATE)
                    and audio_queue.qsize() < 8
                ):
                    if (time.perf_counter() - last_partial_done_ts) * 1000.0 >= partial_interval_ms:
                        draft_audio = np.concatenate(speech_chunks)
                        res = SharedASREngine.transcribe(draft_audio, cfg, is_final=False, beam_size=1)
                        last_partial_done_ts = time.perf_counter()
                        if res.text and res.text != last_partial_text:
                            last_partial_text = res.text
                            self.caption_received.emit(
                                res.text,
                                False,
                                {"rtf": res.rtf, "duration": res.audio_sec, "source": self._source_kind},
                            )

            if in_speech and speech_samples >= int(0.3 * TARGET_SAMPLE_RATE):
                _commit_final("engine_stopped")
        except Exception as exc:
            self.error_occurred.emit(f"实时转写运行异常：{exc}")
        finally:
            capturer.stop()
            self._capturer = None
            self.level_changed.emit(0.0, 0.0)
            self.status_changed.emit("监听已停止")
            self.running_changed.emit(False)


# ----------------------------------------------------------------------
# Path B: Turn-Based Microphone Utterance Recorder (Chat & Main Panel Input)
# ----------------------------------------------------------------------
class _UtteranceTranscribeWorker(QThread):
    status_changed = Signal(str)
    finished_text = Signal(str)
    error_occurred = Signal(str)

    def __init__(self, audio_16k: np.ndarray, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._audio = audio_16k
        self._config = config
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            audio = self._audio
            if audio.size < int(0.25 * TARGET_SAMPLE_RATE):
                if not self._cancelled:
                    self.error_occurred.emit("录音时间太短，未检测到有效语音。")
                return

            # Trim dead leading/trailing silence via Silero VAD while keeping natural mid-sentence pauses
            try:
                vad = StreamingSileroVAD(threshold=max(0.30, self._config.asr_vad_threshold - 0.05))
                trimmed = vad.trim_leading_trailing_silence(audio, pad_ms=220)
                if trimmed.size >= int(0.25 * TARGET_SAMPLE_RATE):
                    audio = trimmed
            except Exception:
                pass

            if self._cancelled:
                return

            res = SharedASREngine.transcribe(
                audio,
                self._config,
                is_final=True,
                beam_size=3,
                status_callback=lambda msg: self.status_changed.emit(msg),
            )
            if self._cancelled:
                return
            if not res.text:
                self.error_occurred.emit("未识别到清晰英文语音，请靠近麦克风再试一次。")
                return
            self.finished_text.emit(res.text)
        except Exception as exc:
            if not self._cancelled:
                self.error_occurred.emit(f"语音转写失败：{exc}")


class MicUtteranceRecorder(QObject):
    """Click-to-speak microphone recorder that transcribes a full utterance via SharedASREngine."""

    state_changed = Signal(str, str)       # (owner_id, "idle" | "recording" | "transcribing")
    status_changed = Signal(str, str)      # (owner_id, message)
    transcription_ready = Signal(str, str) # (owner_id, english_text)
    error_occurred = Signal(str, str)      # (owner_id, error_msg)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._active_owner: Optional[str] = None
        self._config: Optional[AppConfig] = None
        self._capturer: Optional[AudioSourceCapturer] = None
        self._audio_queue: Optional["queue.Queue[np.ndarray]"] = None
        self._chunks: List[np.ndarray] = []
        self._drain_stop = threading.Event()
        self._drain_thread: Optional[threading.Thread] = None
        self._transcribe_worker: Optional[_UtteranceTranscribeWorker] = None
        self._retired: set[QThread] = set()

    @property
    def active_owner(self) -> Optional[str]:
        return self._active_owner

    @property
    def is_recording(self) -> bool:
        return self._capturer is not None and self._capturer.is_running

    def toggle_recording(self, owner_id: str, config: AppConfig) -> None:
        """Click once to start recording, click again to stop and transcribe into text."""
        if self._active_owner == owner_id and self.is_recording:
            self.stop_and_transcribe()
            return
        if self._active_owner is not None:
            self.cancel()
        self.start_recording(owner_id, config)

    def start_recording(self, owner_id: str, config: AppConfig) -> None:
        self.cancel()
        self._active_owner = owner_id
        self._config = config
        self._chunks = []
        self._audio_queue = queue.Queue()
        self._drain_stop.clear()

        capturer = AudioSourceCapturer(
            self._audio_queue, source_kind="mic", chunk_duration_ms=64, max_queue_chunks=400
        )
        try:
            dev = capturer.start()
        except Exception as exc:
            self._active_owner = None
            self.state_changed.emit(owner_id, "idle")
            self.error_occurred.emit(owner_id, str(exc))
            return

        self._capturer = capturer
        self._drain_thread = threading.Thread(
            target=self._drain_loop, name="MicUtteranceDrain", daemon=True
        )
        self._drain_thread.start()
        self.state_changed.emit(owner_id, "recording")
        self.status_changed.emit(owner_id, f"🎤 正在录音（{dev.name}）… 说完请再次点击停止")

    def _drain_loop(self) -> None:
        max_samples = 60 * TARGET_SAMPLE_RATE  # Safety cap: 60 seconds per utterance
        collected = 0
        assert self._audio_queue is not None
        while not self._drain_stop.is_set():
            try:
                chunk = self._audio_queue.get(timeout=0.08)
                if collected < max_samples:
                    self._chunks.append(chunk)
                    collected += chunk.size
            except queue.Empty:
                continue
        # Flush remaining buffered chunks right after stream stops
        while True:
            try:
                chunk = self._audio_queue.get_nowait()
                if collected < max_samples:
                    self._chunks.append(chunk)
                    collected += chunk.size
            except queue.Empty:
                break

    def stop_and_transcribe(self) -> None:
        if not self.is_recording or self._active_owner is None or self._config is None:
            return
        owner = self._active_owner
        cfg = self._config

        if self._capturer is not None:
            self._capturer.stop()
            self._capturer = None
        self._drain_stop.set()
        if self._drain_thread is not None and self._drain_thread.is_alive():
            self._drain_thread.join(timeout=1.0)
        self._drain_thread = None

        audio = np.concatenate(self._chunks) if self._chunks else np.empty(0, dtype=np.float32)
        self._chunks = []

        self.state_changed.emit(owner, "transcribing")
        self.status_changed.emit(owner, "正在离线转写语音为英文…")

        worker = _UtteranceTranscribeWorker(audio, cfg, self)
        self._transcribe_worker = worker
        self._retired.add(worker)
        worker.status_changed.connect(lambda msg, o=owner: self.status_changed.emit(o, msg))
        worker.finished_text.connect(lambda txt, w=worker, o=owner: self._on_worker_done(w, o, txt))
        worker.error_occurred.connect(lambda err, w=worker, o=owner: self._on_worker_err(w, o, err))
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _on_worker_done(self, worker: _UtteranceTranscribeWorker, owner: str, text: str) -> None:
        if worker is self._transcribe_worker:
            self._transcribe_worker = None
            self._active_owner = None
            self.state_changed.emit(owner, "idle")
            self.transcription_ready.emit(owner, text)

    def _on_worker_err(self, worker: _UtteranceTranscribeWorker, owner: str, err: str) -> None:
        if worker is self._transcribe_worker:
            self._transcribe_worker = None
            self._active_owner = None
            self.state_changed.emit(owner, "idle")
            self.error_occurred.emit(owner, err)

    def _release_worker(self, worker: QThread) -> None:
        self._retired.discard(worker)
        worker.deleteLater()

    def cancel(self) -> None:
        prev_owner = self._active_owner
        self._active_owner = None
        self._drain_stop.set()
        if self._capturer is not None:
            self._capturer.stop()
            self._capturer = None
        if self._drain_thread is not None and self._drain_thread.is_alive():
            self._drain_thread.join(timeout=1.0)
        self._drain_thread = None
        self._chunks = []
        if self._transcribe_worker is not None:
            self._transcribe_worker.cancel()
            self._transcribe_worker = None
        if prev_owner is not None:
            self.state_changed.emit(prev_owner, "idle")

    def shutdown(self) -> None:
        self.cancel()
        for w in list(self._retired):
            if w.isRunning():
                if hasattr(w, "cancel"):
                    w.cancel()
                w.quit()
                w.wait(800)
