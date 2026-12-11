"""Voice manager for Orion."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from typing import Any

from orion.voice.hotkey import GlobalHotkey
from orion.voice.models import MicState, Transcription, TTSState, VoiceSettings
from orion.voice.providers import STTProvider, TTSProvider


class VoiceManager:
    def __init__(
        self,
        *,
        stt: STTProvider | None = None,
        tts: TTSProvider | None = None,
        settings: VoiceSettings | None = None,
        message_callback: Callable[[str], Any] | None = None,
        mic_capture: Any = None,
    ) -> None:
        self.stt = stt
        self.tts = tts
        self.settings = settings or VoiceSettings()
        self.message_callback = message_callback
        self._mic_capture = mic_capture
        if mic_capture is not None:
            configure_endpointing = getattr(mic_capture, "set_speech_end_callback", None)
            if callable(configure_endpointing):
                configure_endpointing(self._on_capture_speech_end)
        self.mic_state = MicState.IDLE if self.settings.mic_enabled else MicState.DISABLED
        self.tts_state = TTSState.IDLE
        self._listening = False
        self._audio_buffer = bytearray()
        self._lock = threading.RLock()
        self._hotkey: GlobalHotkey | None = None
        self._wake_word: Any = None
        self.last_error: str | None = None

    # -- mic control -----------------------------------------------------

    @property
    def mic_enabled(self) -> bool:
        return self.settings.mic_enabled

    def enable_mic(self) -> None:
        self.settings.mic_enabled = True
        if self.mic_state is MicState.DISABLED:
            self.mic_state = MicState.IDLE

    def disable_mic(self) -> None:
        self.settings.mic_enabled = False
        self.mic_state = MicState.DISABLED
        self._listening = False

    def push_to_talk_start(self) -> bool:
        if self.settings.barge_in_enabled and self.is_speaking:
            # The user starting to talk always wins over Orion's own speech.
            self.stop_speaking()
        if not self.settings.mic_enabled or not self.settings.push_to_talk_enabled:
            self.last_error = "microphone disabled"
            return False
        self._audio_buffer.clear()
        if self._mic_capture is not None:
            try:
                self._mic_capture.start()
            except Exception as exc:
                self.last_error = str(exc)
                self.mic_state = MicState.ERROR
                self._listening = False
                return False
        self._listening = True
        self.mic_state = MicState.LISTENING
        return True

    def push_to_talk_stop(self) -> Transcription | None:
        if not self._listening:
            return None
        self._listening = False
        self.mic_state = MicState.IDLE
        captured = b""
        if self._mic_capture is not None:
            with contextlib.suppress(Exception):
                captured = self._mic_capture.stop()
        audio = captured or bytes(self._audio_buffer)
        self._audio_buffer.clear()
        if self.stt is None:
            self.last_error = "STT unavailable"
            return None
        try:
            transcript = self.stt.transcribe(audio)
        except Exception as exc:
            self.last_error = str(exc)
            self.mic_state = MicState.ERROR
            return None
        if transcript.requires_confirmation or (
            self.settings.confirm_low_confidence
            and transcript.confidence < self.settings.confidence_threshold
        ):
            transcript.requires_confirmation = True
        return transcript

    def capture_audio(self, chunk: bytes) -> None:
        if self._listening:
            self._audio_buffer.extend(chunk)

    def _on_capture_speech_end(self) -> None:
        """VAD endpointing: finish the utterance and submit the transcript."""
        if not self.settings.vad_enabled or not self._listening:
            return
        transcript = self.push_to_talk_stop()
        if transcript is not None:
            self.submit_transcription(transcript)

    @property
    def is_listening(self) -> bool:
        return self._listening

    # -- transcription submission ----------------------------------------

    def submit_transcription(self, transcript: Transcription, *, confirmed: bool = True) -> bool:
        if transcript.requires_confirmation and not confirmed:
            return False
        if self.message_callback is not None:
            try:
                self.message_callback(transcript.text)
            except Exception as exc:
                self.last_error = str(exc)
                return False
        return True

    # -- TTS -------------------------------------------------------------

    def speak(self, text: str, *, sensitive: bool = False) -> bool:
        if not self.settings.tts_enabled or self.tts is None:
            self.last_error = "TTS unavailable"
            return False
        if sensitive and not self.settings.speak_sensitive:
            self.last_error = "sensitive content not spoken"
            return False
        if self.settings.in_quiet_hours():
            self.last_error = "quiet hours"
            return False
        setter = getattr(self.tts, "set_voice", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(self.settings.tts_voice)
        speed_setter = getattr(self.tts, "set_speed", None)
        if callable(speed_setter):
            with contextlib.suppress(Exception):
                speed_setter(self.settings.tts_speed)
        self.tts_state = TTSState.SPEAKING
        try:
            self.tts.speak(text)
        except Exception as exc:
            self.last_error = str(exc)
            self.tts_state = TTSState.IDLE
            return False
        self.tts_state = TTSState.IDLE
        return True

    def set_tts_voice(self, voice: str) -> bool:
        """Select the TTS voice and persist it for this process."""
        name = str(voice or "").strip()
        if not name:
            return False
        self.settings.tts_voice = name
        setter = getattr(self.tts, "set_voice", None)
        if callable(setter):
            try:
                return bool(setter(name))
            except Exception as exc:
                self.last_error = str(exc)
                return False
        return True

    def available_tts_voices(self) -> tuple[str, ...]:
        lister = getattr(self.tts, "available_voices", None)
        if not callable(lister):
            return ()
        try:
            return tuple(lister())
        except Exception:
            return ()

    def set_tts_speed(self, speed: float) -> bool:
        """Set the speaking rate (clamped to 0.5-2.0) and forward it to TTS."""
        try:
            value = max(0.5, min(float(speed), 2.0))
        except (TypeError, ValueError):
            return False
        self.settings.tts_speed = value
        setter = getattr(self.tts, "set_speed", None)
        if callable(setter):
            try:
                return bool(setter(value))
            except Exception as exc:
                self.last_error = str(exc)
                return False
        return True

    def stop_speaking(self) -> None:
        if self.tts is not None:
            with contextlib.suppress(Exception):
                self.tts.stop()
        self.tts_state = TTSState.INTERRUPTED

    @property
    def is_speaking(self) -> bool:
        return self.tts is not None and self.tts.is_speaking

    # -- global hotkey ----------------------------------------------------

    def configure_hotkey(self, spec: str = "ctrl+shift+space") -> bool:
        """Register the global push-to-talk hotkey, replacing any previous one."""
        self.stop_hotkey()
        if not self.settings.push_to_talk_enabled:
            self.last_error = "push-to-talk is disabled"
            return False
        hotkey = GlobalHotkey(
            spec, on_press=self.push_to_talk_start, on_release=self._on_hotkey_release
        )
        if not hotkey.start():
            self.last_error = hotkey.error or "global hotkey could not be registered"
            return False
        self._hotkey = hotkey
        return True

    def stop_hotkey(self) -> None:
        hotkey = self._hotkey
        self._hotkey = None
        if hotkey is not None:
            hotkey.stop()

    def _on_hotkey_release(self) -> None:
        transcript = self.push_to_talk_stop()
        if transcript is not None:
            self.submit_transcription(transcript)

    # -- wake word --------------------------------------------------------

    def set_wake_word_detector(self, detector: Any) -> None:
        """Attach the optional wake-word detector (``None`` disables it)."""
        self._wake_word = detector

    def feed_wake_word(self, chunk: bytes) -> bool:
        """Feed always-on audio; start push-to-talk when the wake word fires."""
        detector = self._wake_word
        if detector is None or self._listening:
            return False
        try:
            detected = bool(detector.feed(chunk))
        except Exception as exc:
            self.last_error = str(exc)
            return False
        if not detected:
            return False
        reset = getattr(detector, "reset", None)
        if callable(reset):
            reset()
        return self.push_to_talk_start()

    # -- health ----------------------------------------------------------

    def health(self) -> dict[str, bool]:
        return {
            "stt": self.stt.health_check() if self.stt is not None else False,
            "tts": self.tts.health_check() if self.tts is not None else False,
            "mic_enabled": self.settings.mic_enabled,
        }
