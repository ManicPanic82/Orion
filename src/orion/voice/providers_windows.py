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

import contextlib
import importlib.util
import io
import math
import os
import queue
import re
import threading
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

from orion.config.paths import app_data_dir
from orion.voice.models import Transcription
from orion.voice.providers_real import (
    RealSTTProvider,
    RealTTSProvider,
    VoiceProviderCallError,
    VoiceProviderUnavailableError,
)

__all__ = [
    "SoundDeviceMicCapture",
    "create_stt_provider",
    "create_tts_provider",
    "kokoro_available",
    "kokoro_model_paths",
    "stt_runtime_name",
    "whisper_available",
]

_MODEL_ENV = "ORION_WHISPER_MODEL"
_DEVICE_ENV = "ORION_WHISPER_DEVICE"
_COMPUTE_ENV = "ORION_WHISPER_COMPUTE_TYPE"
_MIC_DEVICE_ENV = "ORION_MIC_DEVICE"
_KOKORO_MODEL_ENV = "ORION_KOKORO_MODEL"
_KOKORO_VOICES_ENV = "ORION_KOKORO_VOICES"
_TTS_VOICE_ENV = "ORION_TTS_VOICE"
_TTS_SPEED_ENV = "ORION_TTS_SPEED"
_DEFAULT_MODEL = "tiny.en"
_DEFAULT_KOKORO_MODEL = "kokoro-v1.0.onnx"
_DEFAULT_KOKORO_VOICES = "voices-v1.0.bin"
_DEFAULT_TTS_VOICE = "af_sarah"
_DEFAULT_TTS_SPEED = 1.0


def _configured_mic_device() -> int | str | None:
    """Read the optional microphone selection: an index, a name, or nothing."""
    value = os.environ.get(_MIC_DEVICE_ENV, "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return value


# The i7-6700K has no VNNI instructions: the int8 Kokoro export measured ~3.7x
# slower than realtime, while the fp32 export measured ~0.4x (faster than
# realtime). Default to fp32 and let a faster CPU opt into int8 by path.
_CAPTURE_RATE = 16_000
# int16 peak below ~0.3% of full scale is treated as silence, so the model is
# never asked to invent words for an empty push-to-talk press.
_SILENCE_PEAK = 0.003

_runtime_lock = threading.Lock()
_runtime_name: str | None = None
_model_lock = threading.Lock()
_model_cache: dict[tuple[str, str, str], Any] = {}
_tts_lock = threading.Lock()
_kokoro_cache: dict[tuple[str, str], Any] = {}
_kokoro_voice_cache: dict[str, tuple[str, ...]] = {}


def _module_imports(name: str) -> bool:
    """Return whether ``name`` is importable, without importing it.

    Importing heavy native stacks (faster-whisper pulls CTranslate2 and its
    CUDA libraries) can burn minutes of CPU on a cold start, so presence is
    answered from the import spec. Attribute inspection happens only where a
    module is actually used.
    """
    return importlib.util.find_spec(name) is not None


def _legacy_whisper_supported() -> bool:
    """True only for OpenAI Whisper, never the unrelated database package."""
    if not _module_imports("whisper"):
        return False
    try:
        import whisper
    except Exception:
        return False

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
    """Build a real STT provider; unavailable when no Whisper runtime can run.

    Availability is gated by the actual module the selected runtime needs. A
    cached runtime name alone is not proof that the module is importable (for
    example after a partial install), so no probe is allowed to override the
    module check here.
    """
    runtime = stt_runtime_name()
    required = ("whisper",) if runtime == "openai-whisper" else ("faster_whisper",)
    return RealSTTProvider(
        transcribe_fn=_transcribe_with_whisper,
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


def kokoro_model_paths() -> tuple[Path, Path]:
    """Resolve the Kokoro ONNX model and voices archive.

    Precedence: explicit ``ORION_KOKORO_MODEL`` / ``ORION_KOKORO_VOICES`` paths,
    then ``<data-dir>\\models\\tts``. Model weights are never stored in the repo.
    """
    base = app_data_dir() / "models" / "tts"
    model = Path(os.environ.get(_KOKORO_MODEL_ENV, "").strip() or base / _DEFAULT_KOKORO_MODEL)
    voices = Path(os.environ.get(_KOKORO_VOICES_ENV, "").strip() or base / _DEFAULT_KOKORO_VOICES)
    return model.expanduser(), voices.expanduser()


def kokoro_available() -> bool:
    """True when the package, model weights, voices and audio output exist."""
    if not _module_imports("kokoro_onnx") or not _module_imports("sounddevice"):
        return False
    model, voices = kokoro_model_paths()
    return model.is_file() and voices.is_file()


def _kokoro_engine(model: Path, voices: Path) -> Any:
    key = (str(model), str(voices))
    with _tts_lock:
        engine = _kokoro_cache.get(key)
        if engine is None:
            from kokoro_onnx import Kokoro

            engine = Kokoro(str(model), str(voices))
            _kokoro_cache[key] = engine
        return engine


def _play_samples(samples: Any, sample_rate: int, stop_event: threading.Event) -> None:
    """Play float samples in short blocks so an interrupt lands within ~100 ms."""
    import numpy as np
    import sounddevice as sd

    audio = np.asarray(samples, dtype="float32").reshape(-1)
    block = max(1, int(sample_rate * 0.1))
    with sd.OutputStream(samplerate=int(sample_rate), channels=1, dtype="float32") as stream:
        for start in range(0, len(audio), block):
            if stop_event.is_set():
                return
            stream.write(audio[start : start + block])


_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?…])\s+|\n+")
# Short chunks get audio playing sooner; the synthesis lookahead keeps playback
# continuous, so the cost of a smaller chunk is negligible.
_MAX_SENTENCE_CHARS = 160


def split_sentences(text: str, *, max_chars: int = _MAX_SENTENCE_CHARS) -> list[str]:
    """Split text into speakable chunks bounded by sentence and length."""
    normalized = " ".join(str(text or "").split())
    chunks: list[str] = []
    for part in _SENTENCE_BOUNDARY.split(normalized):
        part = part.strip()
        while len(part) > max_chars:
            window = part[:max_chars]
            cut = max(window.rfind(", "), window.rfind("; "), window.rfind(": "))
            if cut > max_chars // 3:
                cut += 1  # keep the clause punctuation with its chunk
            else:
                cut = window.rfind(" ")
            if cut <= 0:
                cut = max_chars
            chunks.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            chunks.append(part)
    return chunks


class KokoroTTS:
    """Kokoro neural TTS with pipelined sentence-by-sentence playback.

    A bounded producer thread synthesises the next sentence while the current
    one plays, so gaps between sentences are hidden after the first. The stop
    event aborts both synthesis queueing and playback within ~100 ms.
    """

    def __init__(
        self,
        *,
        voice: str | None = None,
        speed: float | None = None,
        engine_factory: Callable[[Path, Path], Any] | None = None,
        player: Callable[[Any, int, threading.Event], None] | None = None,
    ) -> None:
        self._voice = voice or os.environ.get(_TTS_VOICE_ENV, "").strip() or _DEFAULT_TTS_VOICE
        if speed is None:
            try:
                speed = float(os.environ.get(_TTS_SPEED_ENV, "").strip() or _DEFAULT_TTS_SPEED)
            except ValueError:
                speed = _DEFAULT_TTS_SPEED
        self._speed = float(speed)
        self._engine_factory = engine_factory or _kokoro_engine
        self._player = player or _play_samples
        self._lock = threading.Lock()

    @property
    def voice(self) -> str:
        with self._lock:
            return self._voice

    def set_voice(self, voice: str) -> None:
        name = str(voice or "").strip()
        if not name:
            return
        with self._lock:
            self._voice = name

    @property
    def speed(self) -> float:
        with self._lock:
            return self._speed

    def set_speed(self, speed: float) -> None:
        try:
            value = float(speed)
        except (TypeError, ValueError):
            return
        with self._lock:
            self._speed = max(0.5, min(value, 2.0))

    def available_voices(self) -> tuple[str, ...]:
        """Voice names from the voices archive, without loading the model."""
        _model, voices = kokoro_model_paths()
        key = str(voices)
        with self._lock:
            cached = _kokoro_voice_cache.get(key)
        if cached is not None:
            return cached
        if not voices.is_file():
            return ()
        import numpy as np

        archive = np.load(voices, allow_pickle=False)
        try:
            names = tuple(sorted(str(name) for name in archive.files))
        finally:
            close = getattr(archive, "close", None)
            if callable(close):
                close()
        with self._lock:
            _kokoro_voice_cache[key] = names
        return names

    def speak(self, text: str, stop_event: threading.Event) -> None:
        sentences = split_sentences(text)
        if not sentences:
            return
        with self._lock:
            voice, speed = self._voice, self._speed
        engine = self._engine_factory(*kokoro_model_paths())
        queue_: queue.Queue[Any] = queue.Queue(maxsize=2)
        abort = threading.Event()
        errors: list[BaseException] = []
        sentinel = object()

        def produce() -> None:
            try:
                for sentence in sentences:
                    if stop_event.is_set() or abort.is_set():
                        return
                    samples, rate = engine.create(sentence, voice=voice, speed=speed, lang="en-us")
                    while not stop_event.is_set() and not abort.is_set():
                        try:
                            queue_.put((samples, rate), timeout=0.1)
                            break
                        except queue.Full:
                            continue
            except BaseException as exc:  # propagate through the consumer
                errors.append(exc)
            finally:
                while not abort.is_set():
                    try:
                        queue_.put(sentinel, timeout=0.1)
                        break
                    except queue.Full:
                        continue

        worker = threading.Thread(target=produce, name="orion-kokoro-synth", daemon=True)
        worker.start()
        try:
            while not stop_event.is_set():
                try:
                    item = queue_.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is sentinel:
                    break
                samples, rate = item
                self._player(samples, rate, stop_event)
        finally:
            abort.set()
            worker.join(timeout=10.0)
        if errors and not stop_event.is_set():
            raise errors[0]


def _stop_kokoro() -> None:
    # Playback checks the provider's stop event between 100 ms blocks, so the
    # interrupt is bounded without touching a stream owned by another thread.
    return None


def _kokoro_health() -> bool:
    return kokoro_available()


def create_tts_provider() -> RealTTSProvider:
    """Build the best available local TTS provider.

    Kokoro neural TTS is used when its package, weights and audio output are
    present; otherwise the provider falls back to Windows SAPI (pyttsx3). The
    fallback is a real provider, not a mock, and is labelled by ``engine_name``.
    """
    if kokoro_available():
        kokoro = KokoroTTS()
        provider = RealTTSProvider(
            speak_fn=kokoro.speak,
            stop_fn=_stop_kokoro,
            health_fn=_kokoro_health,
            required_modules=("kokoro_onnx", "sounddevice"),
            voice_setter=kokoro.set_voice,
            voice_lister=kokoro.available_voices,
            speed_setter=kokoro.set_speed,
        )
        provider.engine_name = "Kokoro neural TTS"
        return provider
    provider = RealTTSProvider(
        speak_fn=_speak_with_pyttsx3,
        stop_fn=_stop_pyttsx3,
        health_fn=_pyttsx3_health,
        required_modules=("pyttsx3",),
    )
    provider.engine_name = "Windows SAPI (pyttsx3)"
    return provider


class SoundDeviceMicCapture:
    """Bounded 16 kHz mono int16 microphone capture via ``sounddevice``.

    Energy-based endpointing runs on the audio callback; when speech stops it
    invokes the registered callback on a separate short-lived thread, so the
    audio thread never blocks on transcription or stream shutdown.

    The input device is selectable by index or name, or via ``ORION_MIC_DEVICE``.
    Device loss is recorded (``last_error``) and ``restart`` reopens the stream
    instead of pretending capture is still running.
    """

    def __init__(
        self,
        *,
        samplerate: int = _CAPTURE_RATE,
        device: int | str | None = None,
    ) -> None:
        self._samplerate = int(samplerate)
        self._device = device if device is not None else _configured_mic_device()
        self._stream: Any = None
        self._frames: list[bytes] = []
        self._lock = threading.Lock()
        self._speech_end_callback: Callable[[], None] | None = None
        self._detector: Any = None
        self._end_requested = threading.Event()
        self._last_error: str | None = None

    @property
    def device(self) -> int | str | None:
        return self._device

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._stream is not None

    @staticmethod
    def list_input_devices() -> list[dict[str, Any]]:
        """Enumerate input-capable devices; an empty list when none can be listed."""
        if importlib.util.find_spec("sounddevice") is None:
            return []
        try:
            import sounddevice as sd

            default = getattr(getattr(sd, "default", None), "device", (None, None))
            default_input = default[0] if isinstance(default, (tuple, list)) and default else None
            devices: list[dict[str, Any]] = []
            for index, item in enumerate(sd.query_devices()):
                channels = int(item.get("max_input_channels", 0) or 0)
                if channels <= 0:
                    continue
                devices.append(
                    {
                        "index": index,
                        "name": str(item.get("name", "")),
                        "channels": channels,
                        "default_samplerate": float(item.get("default_samplerate", 0.0) or 0.0),
                        "is_default": index == default_input,
                    }
                )
            return devices
        except Exception:
            return []

    def set_speech_end_callback(self, callback: Callable[[], None] | None) -> None:
        self._speech_end_callback = callback

    def _request_speech_end(self) -> None:
        if self._end_requested.is_set():
            return
        self._end_requested.set()
        callback = self._speech_end_callback
        if callback is None:
            return
        threading.Thread(target=callback, name="orion-vad-endpoint", daemon=True).start()

    @staticmethod
    def is_available() -> bool:
        if importlib.util.find_spec("sounddevice") is None:
            return False
        try:
            import sounddevice as sd

            device = sd.query_devices(kind="input")
            return bool(device and int(device.get("max_input_channels", 0)) > 0)
        except Exception:
            return False

    def start(self) -> None:
        if importlib.util.find_spec("sounddevice") is None:
            raise VoiceProviderUnavailableError(
                "microphone capture requires sounddevice",
                reason="sounddevice is not installed",
                missing_modules=("sounddevice",),
            )
        import sounddevice as sd

        from orion.voice.vad import SilenceDetector

        with self._lock:
            if self._stream is not None:
                return
            self._frames.clear()
            self._end_requested.clear()
            self._last_error = None
            self._detector = SilenceDetector(sample_rate=self._samplerate)

            def _callback(indata: Any, _frames: int, _time: Any, status: Any) -> None:
                if status:
                    # Overflow/underflow flags are throttled by the device; keep
                    # the most recent one visible instead of dropping audio silently.
                    self._last_error = f"audio input status: {status}"
                chunk = bytes(indata)
                with self._lock:
                    self._frames.append(chunk)
                    detector = self._detector
                if detector is not None and detector.feed(chunk):
                    self._request_speech_end()

            stream = None
            try:
                kwargs: dict[str, Any] = {
                    "samplerate": self._samplerate,
                    "channels": 1,
                    "dtype": "int16",
                    "callback": _callback,
                }
                if self._device is not None:
                    kwargs["device"] = self._device
                stream = sd.RawInputStream(**kwargs)
                stream.start()
            except Exception as exc:
                if stream is not None:
                    with contextlib.suppress(Exception):
                        stream.close()
                self._last_error = f"microphone unavailable: {exc}"
                raise VoiceProviderUnavailableError(
                    "microphone input device could not be opened",
                    reason=str(exc),
                ) from exc
            self._stream = stream

    def restart(self) -> None:
        """Reopen the selected device after loss; raises if it is still gone."""
        self.stop()
        self.start()

    def stop(self) -> bytes:
        with self._lock:
            stream = self._stream
            self._stream = None
            self._detector = None
            raw = b"".join(self._frames)
            self._frames.clear()
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                self._last_error = f"microphone stream stop failed ({type(exc).__name__}: {exc})"
            finally:
                with contextlib.suppress(Exception):
                    stream.close()
        if not raw:
            return b""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self._samplerate)
            wf.writeframes(raw)
        return buf.getvalue()
