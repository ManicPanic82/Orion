"""Qt-free tests for the Resident AI voice view model.

Availability is asserted only from injected provider state. The fake manager
records calls; no test claims a real utterance or a connected mock.
"""

from __future__ import annotations

from types import SimpleNamespace

from orion.ui.viewmodels.resident_ai_voice_vm import ResidentAIVoiceViewModel


def _manager(*, available: bool = True, is_mock: bool = False, reason: str = ""):
    spoken: list[tuple[str, bool]] = []
    stopped: list[bool] = []

    def speak(text: str, *, sensitive: bool = False) -> bool:
        spoken.append((text, sensitive))
        return True

    manager = SimpleNamespace(
        tts=SimpleNamespace(
            is_mock=is_mock,
            is_available=available,
            unavailable_reason=reason,
        ),
        is_speaking=False,
        speak=speak,
        stop_speaking=lambda: stopped.append(True),
    )
    return manager, spoken, stopped


def test_no_services_is_unavailable() -> None:
    vm = ResidentAIVoiceViewModel()

    assert vm.is_available is False
    assert "No Core services are connected" in vm.unavailable_reason
    assert vm.speak("hello") is False


def test_remote_provider_is_unavailable_with_an_honest_reason() -> None:
    vm = ResidentAIVoiceViewModel.from_provider(SimpleNamespace(mode="remote"))

    assert vm.is_available is False
    assert "Remote mode" in vm.unavailable_reason


def test_missing_voice_manager_names_the_service() -> None:
    vm = ResidentAIVoiceViewModel(SimpleNamespace(task_manager=object()))

    assert vm.is_available is False
    assert "voice manager" in vm.unavailable_reason


def test_mock_tts_is_never_presented_as_real() -> None:
    manager, spoken, _ = _manager(is_mock=True)
    vm = ResidentAIVoiceViewModel(SimpleNamespace(voice_manager=manager))

    assert vm.is_available is False
    assert "mock" in vm.unavailable_reason.lower()
    assert vm.speak("hello") is False
    assert spoken == []


def test_unavailable_tts_reports_and_bounds_its_reason() -> None:
    manager, _, _ = _manager(available=False, reason="x" * 500)
    vm = ResidentAIVoiceViewModel(SimpleNamespace(voice_manager=manager))

    assert vm.is_available is False
    assert vm.unavailable_reason.startswith("Text-to-speech is unavailable:")
    assert len(vm.unavailable_reason) < 220


def test_speak_and_stop_delegate_to_the_voice_manager() -> None:
    manager, spoken, stopped = _manager()
    vm = ResidentAIVoiceViewModel(SimpleNamespace(voice_manager=manager))

    assert vm.is_available is True
    assert vm.unavailable_reason == ""
    assert vm.speak("Hello there", sensitive=True) is True
    vm.stop()

    assert spoken == [("Hello there", True)]
    assert stopped == [True]


def test_empty_text_is_not_spoken() -> None:
    manager, spoken, _ = _manager()
    vm = ResidentAIVoiceViewModel(SimpleNamespace(voice_manager=manager))

    assert vm.speak("   ") is False
    assert spoken == []
