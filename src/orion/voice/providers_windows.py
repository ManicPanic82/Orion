"""Concrete Windows/local voice providers built on the real provider contracts.

These adapters are intentionally implemented in terms of the existing
:class:`RealSTTProvider` and :class:`RealTTSProvider` boundaries. They never
fabricate a transcript or spoken audio: if a local runtime is missing they
report an explicit unavailable state instead of pretending to be connected.

Speech-to-text uses ``faster-whisper`` (CTranslate2, CPU-friendly) when it is
installed. The unrelated PyPI package named ``whisper`` is a Graphite database
client, so it is only accepted as an STT runtime when it exposes OpenAI
Whisper's ``load_model`` API. Ambiguous modules are rejected rather than
misreported as a working STT engine.
"""

from __future__ import annotations

import importlib.util
import io
import math
import os
import threading
import wave
from typing import Any

from orion.voice.models import Transcription
from orion.voice.providers_real import (
    RealSTTProvider,
    RealTTSProvider,
    VoiceProviderCallError,
    VoiceProviderUnavailableError,
)

__all__ = [
    "create_stt_provider",
    "create_tts_provider",
    "stt_runtime_name",
    "whisper_available",
]

_MODEL_ENV = "ORION_WHISPER_MODEL"
_DEVICE_ENV = "ORION_WHISPER_DEVICE"
_COMPUTE_ENV = "ORION_WHISPER_COMPUTE_TYPE"
_DEFAULT_MODEL = "tiny.en"
_CAPTURE_RATE = 16_000
# int16 peak below ~0.3% of full scale is treated as silence, so the model is
# never asked to invent words for an empty push-to-talk press.
_SILENCE_PEAK = 0.003

_runtime_lock = threading.Lock()
_runtime_name: str | None = None
_model_lock = threading.Lock()
_model_cache: dict[tuple[str, str, str], Any] = {}


def _module_imports(name: str) -> bool:
    if importlib.util.find_spec(name) is None:
        return False
    try:
        __import__(name)
    except Exception:
        return False
    return True


def _legacy_whisper_supported() -> bool:
    """True only for OpenAI Whisper, never the unrelated database package."""
    if not _module_imports("whisper"):
        return False
    import whisper

    return callable(getattr(whisper, "load_model", None))


def stt_runtime_name() -> str:
    """Return the usable STT runtime name, or ``""`` when none is installed."""
    global _runtime_name
    if _runtime_name is not None:
        return _runtime_name
    with _runtime_lock:
        if _runtime_name is None:
            if _module_imports("faster_whisper"):
                _runtime_name = "faster-whisper"
            elif _legacy_whisper_supported():
                _runtime_name = "openai-whisper"
            else:
                _runtime_name = ""
    return _runtime_name


def whisper_available() -> bool:
    """Return whether a supported local STT runtime exists.

    The name is retained for compatibility; the check is runtime-agnostic.
    """
    return bool(stt_runtime_name())


def _decode_audio(audio: bytes) -> tuple[Any, int]:
    """Decode 16-bit PCM (raw or WAV) to mono float32 in [-1, 1]."""
    import numpy as np

    if not isinstance(audio, (bytes, bytearray)) or len(audio) < 2:
        raise VoiceProviderCallError(
            "speech-to-text received no audio", reason="empty audio buffer"
        )
    channels, width, rate = 1, 2, _CAPTURE_RATE
    payload = bytes(audio)
    if payload[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(payload), "rb") as handle:
                channels = handle.getnchannels()
                width = handle.getsampwidth()
                rate = handle.getframerate()
                payload = handle.readframes(handle.getnframes())
        except (wave.Error, EOFError) as error:
            raise VoiceProviderCallError(
                "speech-to-text audio is not a valid WAV file",
                reason=type(error).__name__,
            ) from None
    if width != 2:
        raise VoiceProviderCallError(
            f"speech-to-text requires 16-bit PCM audio (got {width * 8}-bit)",
            reason="unsupported sample width",
        )
    if rate <= 0 or channels <= 0:
        raise VoiceProviderCallError(
            "speech-to-text audio has invalid format metadata",
            reason="invalid sample rate or channel count",
        )
    samples = np.frombuffer(payload, dtype="<i2")
    if channels > 1:
        usable = samples.size - (samples.size % channels)
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    waveform = samples.astype("float32") / 32768.0
    if rate != _CAPTURE_RATE and waveform.size:
        duration = waveform.size / rate
        target = int(round(duration * _CAPTURE_RATE))
        positions = np.linspace(0.0, waveform.size - 1, num=max(target, 1))
        waveform = np.interp(positions, np.arange(waveform.size), waveform).astype("float32")
    return waveform, _CAPTURE_RATE


def _reject_silence(waveform: Any) -> None:
    import numpy as np

    peak = float(np.max(np.abs(waveform))) if waveform.size else 0.0
    if peak < _SILENCE_PEAK:
        raise VoiceProviderCallError(
            "no speech detected in recorded audio",
            reason=f"peak amplitude {peak:.4f} below silence threshold",
        )


def _faster_whisper_model(model_name: str) -> Any:
    from faster_whisper import WhisperModel

    device = os.environ.get(_DEVICE_ENV, "cpu").strip() or "cpu"
    compute = os.environ.get(_COMPUTE_ENV, "").strip()
    if not compute:
        compute = "float16" if device == "cuda" else "int8"
    key = (model_name, device, compute)
    with _model_lock:
        model = _model_cache.get(key)
        if model is None:
            model = WhisperModel(model_name, device=device, compute_type=compute)
            _model_cache[key] = model
    return model


def _transcribe_with_faster_whisper(waveform: Any, *, model_name: str) -> tuple[str, float, str]:
    model = _faster_whisper_model(model_name)
    language = "en" if model_name.endswith(".en") else None
    segments, info = model.transcribe(
        waveform,
        beam_size=5,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        language=language,
    )
    collected = list(segments)
    text = " ".join(segment.text.strip() for segment in collected).strip()
    logprobs = [
        float(segment.avg_logprob)
        for segment in collected
        if getattr(segment, "avg_logprob", None) is not None
    ]
    # exp(mean avg_logprob) is a coarse, honest confidence proxy rather than the
    # fabricated 1.0 used by the previous adapter.
    confidence = max(0.0, min(1.0, math.exp(sum(logprobs) / len(logprobs)))) if logprobs else 0.0
    detected = str(getattr(info, "language", "") or "")
    return text, confidence, detected or (language or "en")


def _transcribe_with_legacy_whisper(waveform: Any, *, model_name: str) -> tuple[str, float, str]:
    import whisper

    model = whisper.load_model(model_name)
    result = model.transcribe(waveform, fp16=False)
    text = str(result.get("text", "")).strip()
    language = str(result.get("language", "") or "en")
    return text, 0.0, language


def _transcribe_with_whisper(audio: bytes) -> Transcription:
    runtime = stt_runtime_name()
    if not runtime:
        raise VoiceProviderUnavailableError(
            "local Whisper runtime is unavailable",
            reason="neither faster_whisper nor OpenAI whisper is importable",
            missing_modules=("faster_whisper",),
        )
    model_name = os.environ.get(_MODEL_ENV, _DEFAULT_MODEL).strip() or _DEFAULT_MODEL
    waveform, _rate = _decode_audio(audio)
    _reject_silence(waveform)
    if runtime == "faster-whisper":
        text, confidence, language = _transcribe_with_faster_whisper(
            waveform, model_name=model_name
        )
    else:
        text, confidence, language = _transcribe_with_legacy_whisper(
            waveform, model_name=model_name
        )
    if not text:
        raise VoiceProviderCallError(
            "local Whisper returned an empty transcript",
            reason="empty transcript",
        )
    return Transcription(
        text=text,
        confidence=round(confidence, 3),
        language=language,
    )


def create_stt_provider() -> RealSTTProvider:
    """Build a real STT provider; unavailable when no Whisper runtime can run."""
    runtime = stt_runtime_name()
    required = ("whisper",) if runtime == "openai-whisper" else ("faster_whisper",)
    return RealSTTProvider(
        transcribe_fn=_transcribe_with_whisper,
        availability_probe=whisper_available,
        required_modules=required,
    )


def _speak_with_pyttsx3(text: str, stop_event: threading.Event) -> None:
    import pythoncom
    import pyttsx3

    # pyttsx3/comtypes requires COM to be initialised on the thread that both
    # creates and drives the SAPI engine. Agent replies arrive on worker
    # threads, so without this the engine can block forever waiting for events
    # that are never pumped.
    pythoncom.CoInitialize()
    try:
        engine = pyttsx3.init()
        engine.setProperty("rate", 180)

        def on_word(name: str | None = None, location: int = 0, length: int = 0) -> None:
            # The SAPI driver emits started-word for both stream and word
            # events; check the interrupt flag on every one of them.
            if stop_event.is_set():
                engine.stop()

        engine.connect("started-word", on_word)
        engine.say(text)
        engine.runAndWait()
        if stop_event.is_set():
            engine.stop()
    finally:
        pythoncom.CoUninitialize()


def _stop_pyttsx3() -> None:
    # pyttsx3 engines are process-local; a fresh engine is created per speak.
    # The stop event is the authoritative interrupt checked during speech.
    return None


def _pyttsx3_health() -> bool:
    return importlib.util.find_spec("pyttsx3") is not None


def create_tts_provider() -> RealTTSProvider:
    """Build a real local TTS provider using pyttsx3."""
    return RealTTSProvider(
        speak_fn=_speak_with_pyttsx3,
        stop_fn=_stop_pyttsx3,
        health_fn=_pyttsx3_health,
        required_modules=("pyttsx3",),
    )
