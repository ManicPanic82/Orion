"""VAD endpointing, capture dispatch, and barge-in for the voice stack."""

from __future__ import annotations

import struct
import sys
import threading

from orion.voice import providers_windows as windows
from orion.voice.manager import VoiceManager
from orion.voice.models import VoiceSettings
from orion.voice.providers import MockSTTProvider, MockTTSProvider
from orion.voice.vad import SilenceDetector


def _pcm(amplitude: int, samples: int) -> bytes:
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


def test_silence_detector_ends_after_speech_then_silence() -> None:
    detector = SilenceDetector(silence_ms=100, min_speech_ms=100, sample_rate=16_000)

    assert detector.feed(_pcm(0, 800)) is False  # 50 ms silence, no speech yet
    assert detector.feed(_pcm(5_000, 1_600)) is False  # 100 ms speech
    assert detector.feed(_pcm(0, 800)) is False  # 50 ms silence
    assert detector.feed(_pcm(0, 800)) is True  # 100 ms of silence in total


def test_silence_detector_ignores_a_short_blip() -> None:
    detector = SilenceDetector(silence_ms=100, min_speech_ms=100, sample_rate=16_000)

    detector.feed(_pcm(5_000, 160))  # 10 ms of speech

    assert detector.feed(_pcm(0, 1_600)) is False


def test_silence_detector_bounds_an_utterance_with_no_speech() -> None:
    detector = SilenceDetector(max_utterance_ms=100, sample_rate=16_000)

    assert detector.feed(_pcm(0, 1_600)) is True


def test_capture_dispatches_speech_end_off_the_audio_callback(
    monkeypatch,
) -> None:
    class _FakeStream:
        def __init__(self, **kwargs) -> None:
            self.callback = kwargs["callback"]

        def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

        def close(self) -> None:
            return None

    class _FakeSoundDevice:
        __spec__ = object()

        @staticmethod
        def RawInputStream(**kwargs) -> _FakeStream:
            return _FakeStream(**kwargs)

    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSoundDevice)
    ended = threading.Event()
    capture = windows.SoundDeviceMicCapture()
    capture.set_speech_end_callback(ended.set)
    capture.start()

    callback = capture._stream.callback
    callback(_pcm(5_000, 4_800), 4_800, None, None)
    callback(_pcm(0, 16_000), 16_000, None, None)

    assert ended.wait(2.0)
    capture.stop()


class _FakeMic:
    def __init__(self) -> None:
        self.callback = None
        self.started = False
        self.stopped = False

    def set_speech_end_callback(self, callback) -> None:
        self.callback = callback

    def start(self) -> None:
        self.started = True

    def stop(self) -> bytes:
        self.stopped = True
        return b"RIFF"


def test_vad_endpointing_finishes_and_submits_the_utterance() -> None:
    mic = _FakeMic()
    received: list[str] = []
    manager = VoiceManager(
        stt=MockSTTProvider(transcript="hello from vad"),
        tts=MockTTSProvider(),
        message_callback=received.append,
        mic_capture=mic,
    )

    assert manager.push_to_talk_start() is True
    assert callable(mic.callback)

    mic.callback()

    assert manager.is_listening is False
    assert received == ["hello from vad"]


def test_vad_endpointing_can_be_disabled() -> None:
    mic = _FakeMic()
    manager = VoiceManager(
        stt=MockSTTProvider(),
        tts=MockTTSProvider(),
        settings=VoiceSettings(vad_enabled=False),
        mic_capture=mic,
    )

    manager.push_to_talk_start()
    mic.callback()

    assert manager.is_listening is True


class _SpeakingTts(MockTTSProvider):
    def __init__(self) -> None:
        super().__init__()
        self.stop_calls = 0

    @property
    def is_speaking(self) -> bool:
        return True

    def stop(self) -> None:
        self.stop_calls += 1


def test_starting_to_talk_barges_in_over_speech() -> None:
    tts = _SpeakingTts()
    manager = VoiceManager(stt=MockSTTProvider(), tts=tts)

    assert manager.push_to_talk_start() is True

    assert tts.stop_calls == 1
    assert manager.tts_state.value == "interrupted"

# -- microphone devices, selection and loss --------------------------------


class _DeviceStream:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.callback = kwargs["callback"]
        self.stop_error: Exception | None = None

    def start(self) -> None:
        return None

    def stop(self) -> None:
        if self.stop_error is not None:
            raise self.stop_error

    def close(self) -> None:
        return None


class _DeviceSoundDevice:
    __spec__ = object()

    class default:
        device = (1, None)

    opened: list[_DeviceStream] = []

    @staticmethod
    def query_devices(kind=None):
        if kind == "input":
            return {"name": "Mic", "max_input_channels": 2, "default_samplerate": 48_000.0}
        return [
            {"name": "Speakers", "max_input_channels": 0, "default_samplerate": 48_000.0},
            {"name": "Mic", "max_input_channels": 2, "default_samplerate": 48_000.0},
        ]

    @classmethod
    def RawInputStream(cls, **kwargs):
        stream = _DeviceStream(**kwargs)
        cls.opened.append(stream)
        return stream


def test_input_devices_are_enumerated_with_the_default_marked(monkeypatch) -> None:
    _DeviceSoundDevice.opened = []
    monkeypatch.setitem(sys.modules, "sounddevice", _DeviceSoundDevice)
    assert windows.SoundDeviceMicCapture.list_input_devices() == [
        {
            "index": 1,
            "name": "Mic",
            "channels": 2,
            "default_samplerate": 48_000.0,
            "is_default": True,
        }
    ]


def test_selected_device_is_passed_to_the_capture_stream(monkeypatch) -> None:
    _DeviceSoundDevice.opened = []
    monkeypatch.setitem(sys.modules, "sounddevice", _DeviceSoundDevice)
    capture = windows.SoundDeviceMicCapture(device="Mic")
    capture.start()
    try:
        assert _DeviceSoundDevice.opened[-1].kwargs["device"] == "Mic"
    finally:
        capture.stop()


def test_mic_device_can_be_configured_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("ORION_MIC_DEVICE", "2")
    assert windows.SoundDeviceMicCapture().device == 2
    monkeypatch.setenv("ORION_MIC_DEVICE", "USB Mic")
    assert windows.SoundDeviceMicCapture().device == "USB Mic"


def test_device_loss_is_recorded_and_restart_reopens_the_stream(monkeypatch) -> None:
    _DeviceSoundDevice.opened = []
    monkeypatch.setitem(sys.modules, "sounddevice", _DeviceSoundDevice)
    capture = windows.SoundDeviceMicCapture()
    capture.start()
    _DeviceSoundDevice.opened[-1].stop_error = OSError("device removed")
    raw = capture.stop()
    assert raw == b""  # nothing was captured, but nothing was fabricated either
    assert "device removed" in (capture.last_error or "")
    capture.start()
    assert len(_DeviceSoundDevice.opened) == 2
    capture.stop()


def test_unopenable_device_raises_and_reports_why(monkeypatch) -> None:
    import pytest

    from orion.voice.providers_real import VoiceProviderUnavailableError

    class _Broken(_DeviceSoundDevice):
        @classmethod
        def RawInputStream(cls, **kwargs):
            raise OSError("no such device")

    monkeypatch.setitem(sys.modules, "sounddevice", _Broken)
    capture = windows.SoundDeviceMicCapture(device=99)
    with pytest.raises(VoiceProviderUnavailableError):
        capture.start()
    assert "no such device" in (capture.last_error or "")
    assert capture.is_running is False
