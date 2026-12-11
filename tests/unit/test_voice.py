"""Tests for voice subsystem."""

from __future__ import annotations

from orion.voice import (
    MockSTTProvider,
    MockTTSProvider,
    VoiceManager,
    VoiceSettings,
)


def test_push_to_talk_captures_only_during_activation() -> None:
    stt = MockSTTProvider(transcript="hello")
    mgr = VoiceManager(stt=stt, tts=MockTTSProvider())
    assert mgr.push_to_talk_start() is True
    mgr.capture_audio(b"abc")
    assert mgr.is_listening is True
    transcript = mgr.push_to_talk_stop()
    assert transcript is not None
    assert transcript.text == "hello"
    assert mgr.is_listening is False


def test_mic_disable_prevents_capture() -> None:
    mgr = VoiceManager(stt=MockSTTProvider(), tts=MockTTSProvider())
    mgr.disable_mic()
    assert mgr.push_to_talk_start() is False


def test_stt_transcript_reaches_message_endpoint() -> None:
    received = []

    def cb(text: str) -> None:
        received.append(text)

    stt = MockSTTProvider(transcript="typed by voice")
    mgr = VoiceManager(stt=stt, tts=MockTTSProvider(), message_callback=cb)
    mgr.push_to_talk_start()
    transcript = mgr.push_to_talk_stop()
    assert mgr.submit_transcription(transcript) is True
    assert received == ["typed by voice"]


def test_tts_plays_and_interrupts() -> None:
    tts = MockTTSProvider()
    mgr = VoiceManager(stt=MockSTTProvider(), tts=tts)
    assert mgr.speak("hello") is True
    mgr.stop_speaking()
    assert mgr.tts_state.value == "interrupted"


def test_quiet_hours_suppress_speech() -> None:
    from datetime import time

    settings = VoiceSettings(quiet_hours_start=time(0, 0), quiet_hours_end=time(23, 59))
    mgr = VoiceManager(stt=MockSTTProvider(), tts=MockTTSProvider(), settings=settings)
    assert mgr.speak("hello") is False
    assert mgr.last_error == "quiet hours"


def test_tts_voice_selection_is_forwarded_and_used_for_speech() -> None:
    class _Tts(MockTTSProvider):
        def __init__(self) -> None:
            super().__init__()
            self.selected: list[str] = []

        def set_voice(self, voice: str) -> bool:
            self.selected.append(voice)
            return True

        def available_voices(self) -> tuple[str, ...]:
            return ("af_sarah", "am_adam")

    tts = _Tts()
    mgr = VoiceManager(stt=MockSTTProvider(), tts=tts)
    assert mgr.available_tts_voices() == ("af_sarah", "am_adam")
    assert mgr.set_tts_voice("am_adam") is True
    assert mgr.settings.tts_voice == "am_adam"
    assert mgr.speak("hello") is True
    assert tts.selected[-1] == "am_adam"


def test_stt_failure_leaves_text_usable() -> None:
    stt = MockSTTProvider(fail=True)
    mgr = VoiceManager(stt=stt, tts=MockTTSProvider())
    mgr.push_to_talk_start()
    transcript = mgr.push_to_talk_stop()
    assert transcript is None
    assert mgr.last_error is not None


def test_tts_failure_leaves_text_usable() -> None:
    tts = MockTTSProvider(fail=True)
    mgr = VoiceManager(stt=MockSTTProvider(), tts=tts)
    assert mgr.speak("hello") is False
    assert mgr.last_error == "TTS failure"

def test_tts_speed_is_forwarded_and_clamped() -> None:
    class _Tts(MockTTSProvider):
        def __init__(self) -> None:
            super().__init__()
            self.speeds: list[float] = []

        def set_speed(self, speed: float) -> bool:
            self.speeds.append(speed)
            return True

    tts = _Tts()
    mgr = VoiceManager(stt=MockSTTProvider(), tts=tts)
    assert mgr.set_tts_speed(1.5) is True
    assert tts.speeds[-1] == 1.5
    assert mgr.set_tts_speed(9.0) is True
    assert tts.speeds[-1] == 2.0
