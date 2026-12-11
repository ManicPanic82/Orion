"""Real STT/TTS provider boundaries.

Provider work is injected as callables so the same contract can be driven by a
real local engine or by an explicitly labelled test fake. No optional audio
library is imported at module import time; availability is detected at
construction. Voice failures are typed and never fabricate a transcript or a
spoken response, so the text path remains usable.
"""

from __future__ import annotations

import importlib.util
import threading
from collections.abc import Callable

from orion.voice.models import AudioRetention, MicState, Transcription
from orion.voice.providers import STTProvider, TTSProvider

__all__ = [
    "AvailabilityProbe",
    "RealSTTProvider",
    "RealTTSProvider",
    "SpeakFn",
    "StopFn",
    "TranscribeFn",
    "VoiceProviderCallError",
    "VoiceProviderError",
    "VoiceProviderUnavailableError",
    "missing_modules",
]


class VoiceProviderError(RuntimeError):
    """Typed base error for real voice providers."""

    error_code = "voice_provider_error"

    def __init__(
        self,
        message: str,
        *,
        reason: str = "",
        missing_modules: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.reason = reason or message
        self.missing_modules = tuple(missing_modules)


class VoiceProviderUnavailableError(VoiceProviderError):
    """The provider is not wired or its runtime is not present."""

    error_code = "voice_provider_unavailable"


class VoiceProviderCallError(VoiceProviderError):
    """The injected provider callable failed or returned invalid data."""

    error_code = "voice_provider_call_failed"


TranscribeFn = Callable[[bytes], Transcription]
SpeakFn = Callable[[str, threading.Event], None]
StopFn = Callable[[], None]
AvailabilityProbe = Callable[[], bool]


def missing_modules(modules: tuple[str, ...]) -> tuple[str, ...]:
    """Return names of modules that cannot be found, without importing them."""
    absent: list[str] = []
    for name in modules:
        try:
            present = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError, AttributeError):
            present = False
        if not present:
            absent.append(name)
    return tuple(absent)


class _AvailabilityMixin:
    """Shared availability evaluation for the two real providers."""

    _module_names: tuple[str, ...] = ()
    _kind: str = "provider"
    _reason: str = ""

    def _evaluate_availability(
        self,
        *,
        callable_present: bool,
        probe: AvailabilityProbe | None,
    ) -> bool:
        self._reason = ""
        if not callable_present:
            self._reason = f"no {self._kind} callable is configured"
            return False
        if probe is not None:
            try:
                ok = bool(probe())
            except Exception as exc:
                self._reason = f"{self._kind} availability probe failed ({type(exc).__name__})"
                return False
            if not ok:
                self._reason = f"{self._kind} availability probe reported unavailable"
                return False
            return True
        absent = missing_modules(self._module_names)
        if absent:
            self._reason = f"missing local {self._kind} modules: " + ", ".join(absent)
            return False
        return True

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    def _require_available(self, operation: str) -> None:
        if not self.is_available:
            raise VoiceProviderUnavailableError(
                f"real {self._kind} cannot {operation}: provider unavailable",
                reason=self.unavailable_reason,
                missing_modules=self.missing_modules,
            )


class RealSTTProvider(_AvailabilityMixin, STTProvider):
    """Local speech-to-text boundary with explicit microphone privacy state."""

    _module_names = ("whisper",)
    _kind = "STT provider"

    def __init__(
        self,
        *,
        transcribe_fn: TranscribeFn | None = None,
        availability_probe: AvailabilityProbe | None = None,
        required_modules: tuple[str, ...] = ("whisper",),
        audio_retention: AudioRetention = AudioRetention.NONE,
    ) -> None:
        self._module_names = tuple(required_modules)
        self._transcribe_fn = transcribe_fn
        self._probe = availability_probe
        self._missing_modules = missing_modules(self._module_names)
        self._listening = False
        self._buffer = bytearray()
        self.mic_state = MicState.DISABLED
        self.audio_retention = audio_retention
        self.is_mock = False
        self.last_error: str | None = None
        if audio_retention is AudioRetention.PERSISTENT:
            # This adapter has no real audio store; do not pretend to retain.
            raise VoiceProviderError(
                "persistent audio retention requires a real storage provider",
                reason="no audio storage callable is configured",
            )
        self._available = self._evaluate_availability(
            callable_present=transcribe_fn is not None,
            probe=availability_probe,
        )

    # -- availability -----------------------------------------------------

    @property
    def is_available(self) -> bool:
        return self._available

    @property
    def missing_modules(self) -> tuple[str, ...]:
        return self._missing_modules

    def health_check(self) -> bool:
        return self.is_available

    # -- microphone privacy state ----------------------------------------

    @property
    def is_listening(self) -> bool:
        return self._listening

    def enable_mic(self) -> None:
        self.mic_state = MicState.IDLE
        self.last_error = None

    def disable_mic(self) -> None:
        self.mic_state = MicState.DISABLED
        self._listening = False
        self.discard_audio()

    def discard_audio(self) -> None:
        """Drop any in-memory audio for the current utterance."""
        self._buffer.clear()

    def start_capture(self) -> bool:
        """Begin a bounded utterance; capture stays off until this is called."""
        if self.mic_state is MicState.DISABLED:
            self.last_error = "microphone disabled"
            return False
        if not self.is_available:
            self.mic_state = MicState.ERROR
            self.last_error = self.unavailable_reason
            raise VoiceProviderUnavailableError(
                "real STT cannot start capture: provider unavailable",
                reason=self.unavailable_reason,
                missing_modules=self.missing_modules,
            )
        self._buffer.clear()
        self._listening = True
        self.mic_state = MicState.LISTENING
        return True

    def capture_audio(self, chunk: bytes) -> bool:
        """Accept a chunk only while actively capturing and enabled."""
        if self.mic_state is MicState.DISABLED or not self._listening:
            return False
        if not self.is_available:
            return False
        if not isinstance(chunk, bytes):
            return False
        self._buffer.extend(chunk)
        return True

    def stop_capture(self) -> bytes:
        audio = bytes(self._buffer)
        self._listening = False
        self.discard_audio()
        if self.mic_state is MicState.LISTENING:
            self.mic_state = MicState.IDLE
        return audio

    def stop_capture_and_transcribe(self) -> Transcription | None:
        if not self._listening:
            return None
        audio = self.stop_capture()
        return self.transcribe(audio)

    # -- contract ---------------------------------------------------------

    def transcribe(self, audio: bytes) -> Transcription:
        self._require_available("transcribe")
        try:
            transcript = self._transcribe_fn(audio)  # type: ignore[misc]
        except VoiceProviderError:
            raise
        except Exception as exc:
            self.last_error = f"STT call failed ({type(exc).__name__})"
            self.mic_state = MicState.ERROR
            raise VoiceProviderCallError(
                "local STT provider call failed",
                reason=type(exc).__name__,
            ) from exc
        if not isinstance(transcript, Transcription):
            self.last_error = "STT provider returned an invalid transcription"
            raise VoiceProviderCallError(self.last_error, reason="invalid result type")
        return transcript


class RealTTSProvider(_AvailabilityMixin, TTSProvider):
    """Local text-to-speech boundary with a real, synchronous interrupt."""

    _module_names = ("pyttsx3",)
    _kind = "TTS provider"

    def __init__(
        self,
        *,
        speak_fn: SpeakFn | None = None,
        stop_fn: StopFn | None = None,
        health_fn: Callable[[], bool] | None = None,
        availability_probe: AvailabilityProbe | None = None,
        required_modules: tuple[str, ...] = ("pyttsx3",),
        voice_setter: Callable[[str], None] | None = None,
        voice_lister: Callable[[], tuple[str, ...]] | None = None,
        speed_setter: Callable[[float], None] | None = None,
    ) -> None:
        self._module_names = tuple(required_modules)
        self._speak_fn = speak_fn
        self._stop_fn = stop_fn
        self._health_fn = health_fn
        self._probe = availability_probe
        self._voice_setter = voice_setter
        self._voice_lister = voice_lister
        self._speed_setter = speed_setter
        self._missing_modules = missing_modules(self._module_names)
        self._stop_event = threading.Event()
        self._speaking = False
        self.is_mock = False
        self.last_error: str | None = None
        self._available = self._evaluate_availability(
            callable_present=speak_fn is not None,
            probe=availability_probe,
        )

    # -- availability -----------------------------------------------------

    @property
    def is_available(self) -> bool:
        return self._available

    @property
    def missing_modules(self) -> tuple[str, ...]:
        return self._missing_modules

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def health_check(self) -> bool:
        if not self.is_available:
            return False
        if self._health_fn is None:
            # Default: provider is "healthy" when its modules are available.
            return True
        try:
            return bool(self._health_fn())
        except Exception:
            return False

    # -- contract ---------------------------------------------------------

    def speak(self, text: str) -> None:
        self._require_available("speak")
        self._stop_event.clear()
        self._speaking = True
        try:
            self._speak_fn(text, self._stop_event)  # type: ignore[misc]
        except VoiceProviderError:
            self._speaking = False
            raise
        except Exception as exc:
            self._speaking = False
            self.last_error = f"TTS call failed ({type(exc).__name__})"
            raise VoiceProviderCallError(
                "local TTS provider call failed",
                reason=type(exc).__name__,
            ) from exc
        self._speaking = False

    def stop(self) -> None:
        """Interrupt queued and active speech before returning."""
        self._stop_event.set()
        if self._stop_fn is not None:
            try:
                self._stop_fn()
            except Exception as exc:
                # Never turn an interrupt into a new external side effect.
                self.last_error = f"TTS stop failed ({type(exc).__name__})"
        self._speaking = False

    def set_voice(self, voice: str) -> bool:
        """Select a voice when the engine exposes one; False means unsupported."""
        if self._voice_setter is None:
            return False
        name = str(voice or "").strip()
        if not name:
            return False
        try:
            self._voice_setter(name)
        except Exception as exc:
            self.last_error = f"TTS voice change failed ({type(exc).__name__})"
            return False
        return True

    def available_voices(self) -> tuple[str, ...]:
        """Voice names the engine can offer, or an empty tuple when unknown."""
        if self._voice_lister is None:
            return ()
        try:
            return tuple(self._voice_lister())
        except Exception:
            return ()

    def set_speed(self, speed: float) -> bool:
        """Set the speaking rate when the engine exposes one."""
        if self._speed_setter is None:
            return False
        try:
            self._speed_setter(float(speed))
        except Exception as exc:
            self.last_error = f"TTS speed change failed ({type(exc).__name__})"
            return False
        return True
