"""The Command Centre autonomy card reflects the enforced mode, not a guess."""

from __future__ import annotations

import pytest

from orion.state.models import AppSnapshot, ComponentStatus, StatusKind
from orion.ui.pages.command_centre import CommandCentrePage
from orion.ui.viewmodels.command_centre_vm import CommandCentreViewModel
from orion.ui.viewmodels.console_vm import ConsoleViewModel


class _AutonomyProvider:
    is_mock = False

    def __init__(self, mode: str | None = "supervised") -> None:
        self._mode = mode

    def autonomy_mode(self) -> str:
        if self._mode is None:
            raise RuntimeError("gateway unavailable")
        return self._mode

    def autonomy_policy_display(self) -> str:
        return "Autonomy Level: Limited (Level 2)"

    def snapshot(self) -> AppSnapshot:
        status = ComponentStatus(
            component_id="test",
            label="Test",
            kind=StatusKind.OPERATIONAL,
            detail="Test provider.",
        )
        return AppSnapshot(status, status, (), (), False)


class _NoAutonomyProvider:
    is_mock = False

    def snapshot(self) -> AppSnapshot:
        status = ComponentStatus(
            component_id="test",
            label="Test",
            kind=StatusKind.OPERATIONAL,
            detail="Test provider.",
        )
        return AppSnapshot(status, status, (), (), False)


def _page(provider: object) -> CommandCentrePage:
    return CommandCentrePage(CommandCentreViewModel(provider, ConsoleViewModel()))


@pytest.mark.parametrize(
    ("mode", "text", "tone"),
    [
        ("assist", "ASSIST", "operational"),
        ("supervised", "SUPERVISED", "operational"),
        ("independent", "INDEPENDENT", "operational"),
        ("restricted", "RESTRICTED", "operational"),
        ("simulated", "SIMULATED", "mock"),
    ],
)
def test_autonomy_card_reports_the_enforced_mode(qtbot, mode, text, tone) -> None:
    page = _page(_AutonomyProvider(mode))
    qtbot.addWidget(page)

    page.refresh()

    assert page.autonomy_text() == text
    assert page.autonomy_tone() == tone
    assert page.autonomy_detail()
    assert "Policy: Autonomy Level: Limited (Level 2)" in page.autonomy_detail()


def test_autonomy_card_is_unknown_without_a_reader(qtbot) -> None:
    page = _page(_NoAutonomyProvider())
    qtbot.addWidget(page)

    page.refresh()

    assert page.autonomy_text() == "UNKNOWN"
    assert page.autonomy_tone() == "unavailable"


def test_autonomy_card_is_unknown_when_the_reader_fails(qtbot) -> None:
    page = _page(_AutonomyProvider(None))
    qtbot.addWidget(page)

    page.refresh()

    assert page.autonomy_text() == "UNKNOWN"
    assert page.autonomy_tone() == "unavailable"
