"""Wake-word detector interface and VoiceManager integration (fake-validated).

This workstation has no microphone, so no test claims a live wake-word
detection; the openWakeWord adapter is exercised with an injected model and the
manager with a fake detector.
"""

from __future__ import annotations

import sys

import pytest

from orion.voice.manager import VoiceManager
from orion.voice.providers import MockSTTProvider, MockTTSProvider
from orion.voice.wake_word import (
    OpenWakeWordDetector,
    WakeWordUnavailableError,
    create_wake_word_detector,
)


class _FakeModel:
    def __init__(self, scores: dict[str, float]) -> None:
        self.scores = scores
        self.reset_calls = 0

    def predict(self, audio) -> dict[str, float]:
        assert len(audio) > 0
        return self.scores

    def reset(self) -> None:
        self.reset_calls += 1


def test_openwakeword_adapter_feeds_pcm_and_applies_the_threshold() -> None:
    model = _FakeModel({"hey_orion": 0.8})
    detector = OpenWakeWordDetector(("model.onnx",), threshold=0.5, model_factory=lambda **_: model)

    assert detector.feed(b"\x01\x00" * 10) is True

    model.scores = {"hey_orion": 0.2}
    assert detector.feed(b"\x01\x00" * 10) is False

    detector.reset()
    assert model.reset_calls == 1


def test_openwakeword_without_models_is_unavailable() -> None:
    assert OpenWakeWordDetector.is_available(()) is False
    assert create_wake_word_detector() is None


def test_missing_runtime_raises_a_typed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "openwakeword", None)
    detector = OpenWakeWordDetector(("missing.onnx",))

    with pytest.raises(WakeWordUnavailableError):
        detector.feed(b"\x00\x00" * 10)


class _FakeWakeWord:
    name = "fake"

    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.fed: list[bytes] = []
        self.resets = 0

    def feed(self, pcm: bytes) -> bool:
        self.fed.append(pcm)
        return self.result

    def reset(self) -> None:
        self.resets += 1


def test_wake_word_starts_push_to_talk_once() -> None:
    detector = _FakeWakeWord()
    manager = VoiceManager(stt=MockSTTProvider(), tts=MockTTSProvider())
    manager.set_wake_word_detector(detector)

    assert manager.feed_wake_word(b"\x00\x00") is True
    assert manager.is_listening is True
    assert detector.resets == 1

    # While listening, further audio is not fed to the detector.
    assert manager.feed_wake_word(b"\x00\x00") is False
    assert len(detector.fed) == 1


def test_wake_word_detector_errors_are_reported() -> None:
    class _Broken:
        name = "broken"

        def feed(self, _pcm: bytes) -> bool:
            raise RuntimeError("model missing")

        def reset(self) -> None:
            return None

    manager = VoiceManager(stt=MockSTTProvider(), tts=MockTTSProvider())
    manager.set_wake_word_detector(_Broken())

    assert manager.feed_wake_word(b"\x00\x00") is False
    assert "model missing" in (manager.last_error or "")
