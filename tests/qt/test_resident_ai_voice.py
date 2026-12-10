"""Resident AI spoken replies: opt-in toggle, worker speech and prompt interrupt.

The voice stack is replaced by an explicit test fake that records calls; no test
claims a real SAPI utterance. The page never speaks on the GUI thread: the
blocking ``speak`` runs on the page's worker pool.
"""

from __future__ import annotations

from types import SimpleNamespace

from orion.state.models import ComponentStatus, StatusKind
from orion.ui.pages.resident_ai import ResidentAIChatPage
from orion.ui.viewmodels.resident_ai_voice_vm import ResidentAIVoiceViewModel


class _FakeVoiceManager:
    """Records speak/stop calls; never produces audio."""

    def __init__(self, *, available: bool = True, is_mock: bool = False) -> None:
        self.spoken: list[tuple[str, bool]] = []
        self.stop_calls = 0
        self.is_speaking = False
        self.tts = SimpleNamespace(
            is_mock=is_mock,
            is_available=available,
            unavailable_reason="" if available else "no local TTS module",
        )

    def speak(self, text: str, *, sensitive: bool = False) -> bool:
        self.spoken.append((text, sensitive))
        return True

    def stop_speaking(self) -> None:
        self.stop_calls += 1


class _FakeResidentViewModel:
    conversation_id = "chat-1"

    def __init__(self, reply_status: str = "complete") -> None:
        self.reply_status = reply_status
        self._messages: list[dict[str, str]] = []

    def conversations(self):
        return [{"conversation_id": "chat-1", "title": "Saved"}]

    def create_conversation(self):
        return self.conversation_id

    def load_conversation(self, _identifier):
        return list(self._messages)

    def model_status(self):
        return ComponentStatus("resident_ai", "CONNECTED", StatusKind.OPERATIONAL, "test model")

    def can_send(self, text):
        return bool(text.strip())

    def stream_reply(self, text, on_delta):
        on_delta("The answer ")
        on_delta("is 42.")
        self._messages = [
            {"role": "user", "content": text, "status": "complete"},
            {"role": "assistant", "content": "The answer is 42.", "status": self.reply_status},
        ]

    def cancel_generation(self):
        return True

    def create_task(self, _text, _request_id):
        return type("Result", (), {"message": "accepted"})()


def _make_page(qtbot, manager: _FakeVoiceManager, *, reply_status: str = "complete"):
    voice = ResidentAIVoiceViewModel(SimpleNamespace(voice_manager=manager))
    page = ResidentAIChatPage(_FakeResidentViewModel(reply_status), voice=voice)
    qtbot.addWidget(page)
    return page


def _send_and_wait(page: ResidentAIChatPage, qtbot) -> None:
    page.input_box().setText("hello Orion")
    qtbot.waitUntil(page.send_button().isEnabled, timeout=5_000)
    page.send_button().click()
    qtbot.waitUntil(lambda: "42" in page.transcript_text(), timeout=5_000)
    qtbot.waitUntil(lambda: not page.stop_button().isVisible(), timeout=5_000)


def test_toggle_off_never_speaks_the_reply(qtbot) -> None:
    manager = _FakeVoiceManager()
    page = _make_page(qtbot, manager)

    assert page.speak_toggle().isChecked() is False
    _send_and_wait(page, qtbot)

    assert manager.spoken == []


def test_toggle_on_speaks_the_completed_reply_on_a_worker(qtbot) -> None:
    manager = _FakeVoiceManager()
    page = _make_page(qtbot, manager)

    page.speak_toggle().setChecked(True)
    _send_and_wait(page, qtbot)

    qtbot.waitUntil(lambda: manager.spoken == [("The answer is 42.", False)], timeout=5_000)


def test_cancelled_turn_is_not_spoken(qtbot) -> None:
    manager = _FakeVoiceManager()
    page = _make_page(qtbot, manager, reply_status="cancelled")

    page.speak_toggle().setChecked(True)
    _send_and_wait(page, qtbot)

    assert manager.spoken == []


def test_stop_speaking_interrupts_through_the_voice_manager(qtbot) -> None:
    manager = _FakeVoiceManager()
    page = _make_page(qtbot, manager)

    page.stop_speaking_button().click()

    assert manager.stop_calls == 1


def test_unchecking_the_toggle_stops_active_speech(qtbot) -> None:
    manager = _FakeVoiceManager()
    page = _make_page(qtbot, manager)

    page.speak_toggle().setChecked(True)
    page.speak_toggle().setChecked(False)

    assert manager.stop_calls == 1


def test_missing_voice_service_disables_the_toggle_with_a_reason(qtbot) -> None:
    voice = ResidentAIVoiceViewModel(SimpleNamespace(task_manager=object()))
    page = ResidentAIChatPage(_FakeResidentViewModel(), voice=voice)
    qtbot.addWidget(page)

    assert page.speak_toggle().isEnabled() is False
    assert page.stop_speaking_button().isEnabled() is False
    assert "voice manager" in page.voice_status_text()


def test_mock_tts_disables_the_toggle_and_is_labelled(qtbot) -> None:
    manager = _FakeVoiceManager(is_mock=True)
    page = _make_page(qtbot, manager)

    assert page.speak_toggle().isEnabled() is False
    assert "mock" in page.voice_status_text().lower()


def test_unavailable_tts_disables_the_toggle_with_its_reason(qtbot) -> None:
    manager = _FakeVoiceManager(available=False)
    page = _make_page(qtbot, manager)

    assert page.speak_toggle().isEnabled() is False
    assert "no local TTS module" in page.voice_status_text()
