"""Inline Allow/Deny controls for pending web requests in Resident AI chat."""

from __future__ import annotations

from orion.conversations.task_proposal import TASK_CONFIRM_SUFFIX
from orion.conversations.web_access import WEB_CONFIRM_SUFFIX
from orion.state.models import ComponentStatus, StatusKind
from orion.ui.pages.resident_ai import ResidentAIChatPage

_CONFIRMATION = 'I can search the web for "datasets". ' + WEB_CONFIRM_SUFFIX


class _FakeResidentViewModel:
    conversation_id = "chat-web"

    def __init__(self, messages: list[dict[str, str]]) -> None:
        self.messages = messages
        self.sent: list[str] = []

    def conversations(self):
        return [{"conversation_id": self.conversation_id, "title": "Saved"}]

    def create_conversation(self):
        return self.conversation_id

    def load_conversation(self, _identifier):
        return list(self.messages)

    def model_status(self):
        return ComponentStatus("resident_ai", "CONNECTED", StatusKind.OPERATIONAL, "test model")

    def can_send(self, text):
        return bool(text.strip())

    def stream_reply(self, text, on_delta):
        self.sent.append(text)
        on_delta("done")
        self.messages = [
            {"role": "user", "content": text, "status": "complete"},
            {"role": "assistant", "content": "Web results used.", "status": "complete"},
        ]

    def cancel_generation(self):
        return True

    def create_task(self, _text, _request_id):
        return type("Result", (), {"message": "accepted"})()


def _page(qtbot, messages):
    vm = _FakeResidentViewModel(messages)
    page = ResidentAIChatPage(vm)
    qtbot.addWidget(page)
    qtbot.waitUntil(lambda: bool(page.transcript_text()), timeout=5_000)
    return page, vm


def _confirmation_messages() -> list[dict[str, str]]:
    return [
        {"role": "user", "content": "search web for datasets", "status": "complete"},
        {"role": "assistant", "content": _CONFIRMATION, "status": "complete"},
    ]


def test_pending_web_request_offers_allow_and_deny(qtbot) -> None:
    page, _vm = _page(qtbot, _confirmation_messages())

    assert not page.allow_web_button().isHidden()
    assert not page.deny_web_button().isHidden()
    assert "pending" in page.web_status_text()


def test_allow_sends_yes_and_hides_the_control_after_the_reply(qtbot) -> None:
    page, vm = _page(qtbot, _confirmation_messages())

    page.allow_web_button().click()

    qtbot.waitUntil(lambda: vm.sent == ["yes"], timeout=5_000)
    qtbot.waitUntil(lambda: page.allow_web_button().isHidden(), timeout=5_000)


def test_deny_sends_no(qtbot) -> None:
    page, vm = _page(qtbot, _confirmation_messages())

    page.deny_web_button().click()

    qtbot.waitUntil(lambda: vm.sent == ["no"], timeout=5_000)


def test_expired_request_disables_the_control(qtbot) -> None:
    page, _vm = _page(qtbot, _confirmation_messages())

    page._expire_web_confirmation()

    assert page.allow_web_button().isEnabled() is False
    assert page.deny_web_button().isEnabled() is False
    assert "expired" in page.web_status_text()


def test_no_confirmation_control_without_a_pending_request(qtbot) -> None:
    page, _vm = _page(
        qtbot,
        [{"role": "assistant", "content": "Just an answer.", "status": "complete"}],
    )

    assert page.allow_web_button().isHidden()


def test_pending_task_offers_allow_task(qtbot) -> None:
    page, _vm = _page(
        qtbot,
        [
            {
                "role": "assistant",
                "content": "I can run: files.list. " + TASK_CONFIRM_SUFFIX,
                "status": "complete",
            }
        ],
    )

    assert not page.allow_web_button().isHidden()
    assert page.allow_web_button().text() == "Allow task"
    assert "Task pending" in page.web_status_text()
