"""Concrete Windows/local voice providers built on the real provider contracts.

These adapters are intentionally implemented in terms of the existing
:class:`RealSTTProvider` and :class:`RealTTSProvider` boundaries. They never
fabricate a transcript or spoken audio: if a local runtime is missing they
report an explicit unavailable state instead of pretending to be connected.
"""

from __future__ import annotations

import importlib.util
import threading

from orion.voice.models import Transcription
from orion.voice.providers_real import (
    RealSTTProvider,
    RealTTSProvider,
    VoiceProviderUnavailableError,
)

__all__ = ["create_stt_provider", "create_tts_provider", "whisper_available"]


def whisper_available() -> bool:
    """Return whether a locally importable Whisper runtime exists."""
    if importlib.util.find_spec("whisper") is None:
        return False
    try:
        import whisper  # noqa: F401 - import is the availability test
    except Exception:
        return False
    return True


def _transcribe_with_whisper(audio: bytes) -> Transcription:
    if not whisper_available():
        raise VoiceProviderUnavailableError(
            "local Whisper runtime is unavailable", reason="whisper import failed"
        )
    import io
    import wave

    import whisper

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(audio)
    model = whisper.load_model("tiny")
    result = model.transcribe(buffer.getvalue(), fp16=False)
    text = str(result.get("text", "")).strip()
    if not text:
        raise VoiceProviderUnavailableError(
            "local Whisper returned an empty transcript", reason="empty transcript"
        )
    return Transcription(text=text, confidence=1.0)


def create_stt_provider() -> RealSTTProvider:
    """Build a real STT provider; unavailable when Whisper cannot run."""
    return RealSTTProvider(
        transcribe_fn=_transcribe_with_whisper,
        availability_probe=whisper_available,
        required_modules=("whisper",),
    )


def _speak_with_pyttsx3(text: str, stop_event: threading.Event) -> None:
    import pyttsx3

    engine = pyttsx3.init()
    engine.setProperty("rate", 180)

    def on_word(_name: str, _position: int, _length: int) -> None:
        if stop_event.is_set():
            engine.stop()

    engine.connect("started-word", on_word)
    engine.say(text)
    engine.runAndWait()
    if stop_event.is_set():
        engine.stop()


def _stop_pyttsx3() -> None:
    # pyttsx3 engines are process-local; a fresh engine is created per speak.
    # The stop event is the authoritative interrupt checked during speech.
    return None


def create_tts_provider() -> RealTTSProvider:
    """Build a real local TTS provider using pyttsx3."""
    return RealTTSProvider(
        speak_fn=_speak_with_pyttsx3,
        stop_fn=_stop_pyttsx3,
        health_fn=lambda: importlib.util.find_spec("pyttsx3") is not None,
        required_modules=("pyttsx3",),
    )
