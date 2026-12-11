"""The Resident AI page is fully usable against the labelled mock provider."""

from __future__ import annotations

from orion.mock.state_provider import MockStateProvider
from orion.ui.pages.resident_ai import ResidentAIChatPage
from orion.ui.viewmodels.console_vm import ConsoleViewModel
from orion.ui.viewmodels.resident_ai_vm import ResidentAIViewModel


def test_mock_provider_makes_the_resident_ai_chat_usable(qtbot) -> None:
    provider = MockStateProvider()
    view_model = ResidentAIViewModel(provider, ConsoleViewModel())
    page = ResidentAIChatPage(view_model)
    qtbot.addWidget(page)

    # The page creates and loads a conversation even without a real model.
    qtbot.waitUntil(lambda: view_model.conversation_id != "", timeout=5_000)

    page.input_box().setText("hello Orion")
    qtbot.waitUntil(page.send_button().isEnabled, timeout=5_000)
    page.send_button().click()

    # A streamed, clearly labelled simulated answer is rendered, and the page
    # returns to an idle state rather than hanging on a generation.
    qtbot.waitUntil(lambda: "[MOCK]" in page.transcript_text(), timeout=5_000)
    qtbot.waitUntil(lambda: page.stop_button().isHidden(), timeout=5_000)
    assert "No model was invoked" in page.transcript_text()
