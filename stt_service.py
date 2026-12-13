"""Speech-to-Text service powered by ffmpeg preprocessing and faster-whisper."""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass

try:
    from .config import AppConfig, get_config
except ImportError:
    from config import AppConfig, get_config


logger = logging.getLogger(__name__)


class STTError(RuntimeError):
    """Raised when audio decoding or speech recognition fails."""


@dataclass(frozen=True)
class TranscriptResult:
    """Output of speech-to-text transcription."""

    text: str
    language: str
    duration_sec: int


class BaseSTTProvider(ABC):
    """Abstract speech-to-text provider interface."""

    @abstractmethod
    def transcribe(self, file_path: str) -> TranscriptResult:
        """Transcribe an audio or video file and return TranscriptResult."""


def load_wav16k_mono_float32(wav_path: str):
    """Read a 16 kHz mono PCM WAV into a float32 numpy array.

    faster-whisper принимает numpy-массив напрямую и при этом не использует
    внутренний декодер PyAV. Это обходит несовместимость новых версий PyAV
    (>=19) с `av.open(..., metadata_errors=...)`, из-за которой распознавание
    падало с `TypeError: open() got an unexpected keyword argument`.
    """
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise STTError(
            "Пакет 'numpy' не установлен. Установите зависимости из requirements.txt."
        ) from exc

    try:
        with wave.open(wav_path, "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sample_rate = wf.getframerate()
            raw_frames = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError) as exc:
        raise STTError(f"Не удалось прочитать WAV после конвертации: {exc}") from exc

    if sample_width != 2:
        raise STTError(f"Ожидался 16-bit PCM WAV, получено {sample_width * 8}-bit")
    if sample_rate != 16000:
        raise STTError(f"Ожидалась частота 16000 Гц, получено {sample_rate} Гц")

    audio = np.frombuffer(raw_frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    return np.ascontiguousarray(audio, dtype=np.float32)


def convert_media_to_wav16k(input_path: str, output_wav_path: str) -> int:
    """Decode arbitrary audio/video via ffmpeg into 16kHz mono PCM WAV and return duration in sec."""
    if not os.path.exists(input_path):
        raise STTError(f"Входной аудиофайл не найден: {input_path}")

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        input_path,
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-af",
        "highpass=f=85,lowpass=f=7500,dynaudnorm",
        "-c:a",
        "pcm_s16le",
        output_wav_path,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise STTError("Утилита 'ffmpeg' не найдена в системе") from exc

    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        raise STTError(f"Ошибка ffmpeg при декодировании аудио: {err}")

    try:
        with wave.open(output_wav_path, "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 16000
            return max(0, round(frames / rate))
    except wave.Error as exc:
        raise STTError(f"Не удалось прочитать WAV после конвертации: {exc}") from exc


class FasterWhisperSTTProvider(BaseSTTProvider):
    """Lazy-loaded faster-whisper provider with VAD filtering."""

    def __init__(
        self,
        *,
        model_size: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str | None = "ru",
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.language = language or None
        self._model = None
        self._load_lock = threading.Lock()

    def _get_model(self):
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is None:
                try:
                    from faster_whisper import WhisperModel
                except ImportError as exc:
                    raise STTError(
                        "Пакет 'faster-whisper' не установлен. Установите зависимости из requirements.txt."
                    ) from exc

                logger.info(
                    "Загрузка faster-whisper model=%s device=%s compute_type=%s",
                    self.model_size,
                    self.device,
                    self.compute_type,
                )
                self._model = WhisperModel(
                    self.model_size,
                    device=self.device,
                    compute_type=self.compute_type,
                )
        return self._model

    def transcribe(self, file_path: str) -> TranscriptResult:
        """Preprocess media with ffmpeg and transcribe with faster-whisper + Silero VAD."""
        fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="svn_")
        os.close(fd)
        try:
            duration_sec = convert_media_to_wav16k(file_path, wav_path)
            audio = load_wav16k_mono_float32(wav_path)
            if audio.size == 0:
                return TranscriptResult(text="", language=self.language or "ru", duration_sec=duration_sec)
            model = self._get_model()
            segments, info = model.transcribe(
                audio,
                language=self.language,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
                beam_size=5,
            )
            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
            text = " ".join(parts).strip()
            detected_lang = getattr(info, "language", None) or (self.language or "ru")
            return TranscriptResult(
                text=text,
                language=str(detected_lang),
                duration_sec=duration_sec,
            )
        finally:
            if os.path.exists(wav_path):
                os.remove(wav_path)


def create_stt_provider(config: AppConfig | None = None) -> BaseSTTProvider:
    """Create configured STT provider."""
    cfg = config or get_config(require_bot_token=False)
    if cfg.stt_engine != "faster-whisper":
        raise STTError(f"Неподдерживаемый STT движок: {cfg.stt_engine}")
    return FasterWhisperSTTProvider(
        model_size=cfg.whisper_model,
        device=cfg.whisper_device,
        compute_type=cfg.whisper_compute_type,
        language=cfg.whisper_language,
    )
