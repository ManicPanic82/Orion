"""Qt page and navigation tests for Voice, Delegation and Gaming.

Pages are constructed offscreen with no services and with duck-typed fakes. The
assertions cover object names, honest status pills and working refresh only;
they never treat a mock adapter as operational.
"""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtWidgets import QLabel, QListWidget, QPushButton

from orion.config.settings import Settings
from orion.core.services import build_default_services
from orion.mock.state_provider import MockStateProvider
from orion.navigation import DESTINATIONS, destination
from orion.ui.main_window import MainWindow
from orion.ui.pages.delegation import DelegationPage
from orion.ui.pages.gaming import GamingPage
from orion.ui.pages.planned_page import PlannedPage
from orion.ui.pages.voice import VoicePage
from orion.ui.viewmodels.gaming_vm import GamingViewModel
from orion.ui.widgets.status_pill import StatusPill


def _provider(**services: object) -> SimpleNamespace:
    return SimpleNamespace(services=SimpleNamespace(**services))


def _services(**services: object) -> SimpleNamespace:
    """Duck-typed CoreServices stand-in for direct view-model injection."""
    return SimpleNamespace(**services)


def _pill(page: object) -> StatusPill:
    pill = page.findChild(StatusPill)  # type: ignore[attr-defined]
    assert pill is not None
    return pill


def _items(page: object, object_name: str) -> list[str]:
    widget = page.findChild(QListWidget, object_name)  # type: ignore[attr-defined]
    assert widget is not None, f"missing list {object_name}"
    return [widget.item(i).text() for i in range(widget.count())]


def _voice_manager(*, is_mock: bool, listening: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        stt=SimpleNamespace(is_mock=is_mock, is_available=True, unavailable_reason=""),
        tts=SimpleNamespace(is_mock=is_mock, is_available=True, unavailable_reason=""),
        health=lambda: {"stt": True, "tts": True},
        mic_enabled=True,
        is_listening=listening,
        is_speaking=False,
        last_error=None,
        settings=SimpleNamespace(
            mic_enabled=True,
            tts_enabled=True,
            push_to_talk_enabled=True,
            confirm_low_confidence=True,
            confidence_threshold=0.7,
            quiet_hours_start=None,
            quiet_hours_end=None,
        ),
    )


# -- voice page -------------------------------------------------------------


def test_voice_page_without_services_is_honestly_unavailable(qtbot) -> None:
    page = VoicePage()
    qtbot.addWidget(page)

    assert page.objectName() == "VoicePage"
    pill = _pill(page)
    assert pill.text() == "UNAVAILABLE"
    assert pill.tone() == "unavailable"
    assert "unavailable" in "\n".join(label.text() for label in page.findChildren(QLabel)).lower()
    assert "No Core services are connected" in "\n".join(_items(page, "VoiceStateList"))
    assert page.findChild(QPushButton, "RefreshButton") is not None


def test_voice_page_shows_mock_provider_and_refreshes(qtbot) -> None:
    manager = _voice_manager(is_mock=True)
    page = VoicePage(_provider(voice_manager=manager))
    qtbot.addWidget(page)

    assert _pill(page).text() == "MOCK"
    assert _pill(page).tone() == "mock"
    assert "Listening: no" in "\n".join(_items(page, "VoiceStateList"))

    manager.is_listening = True
    page.refresh()
    assert "Listening: yes" in "\n".join(_items(page, "VoiceStateList"))


def test_voice_page_shows_real_provider_as_operational(qtbot) -> None:
    page = VoicePage(_provider(voice=_voice_manager(is_mock=False)))
    qtbot.addWidget(page)

    assert _pill(page).text() == "OPERATIONAL"
    assert _pill(page).tone() == "operational"
    assert all("OPERATIONAL" in row for row in _items(page, "VoiceProvidersList"))


# -- delegation page --------------------------------------------------------


def test_delegation_page_without_provider_is_unavailable(qtbot) -> None:
    page = DelegationPage(MockStateProvider())
    qtbot.addWidget(page)

    assert page.objectName() == "DelegationPage"
    assert _pill(page).text() == "UNAVAILABLE"
    assert _pill(page).tone() == "unavailable"
    assert "No Core services are connected" in "\n".join(_items(page, "DelegationTasksList"))


def test_delegation_page_lists_mock_tasks_and_refreshes(qtbot) -> None:
    task = SimpleNamespace(
        task_id="task-abcdefgh",
        parent_task_id="parent-1",
        provider_task_id="mock-1",
        status="completed",
        artifacts=["artifact.py"],
        error=None,
        result={"summary": "mock completed"},
    )
    tasks: list[object] = [task]
    manager = SimpleNamespace(
        provider=SimpleNamespace(is_mock=True, health=lambda: True),
        list_tasks=lambda: list(tasks),
        health=lambda: True,
    )
    page = DelegationPage(_provider(delegation_manager=manager))
    qtbot.addWidget(page)

    assert _pill(page).text() == "MOCK"
    assert _pill(page).tone() == "mock"
    assert "status=completed" in "\n".join(_items(page, "DelegationTasksList"))

    task.status = "failed"
    task.error = "mock failure"
    page.refresh()
    rows = "\n".join(_items(page, "DelegationTasksList"))
    assert "status=failed" in rows
    assert "error=mock failure" in rows


def test_delegation_page_unavailable_provider_is_not_operational(qtbot) -> None:
    manager = SimpleNamespace(
        provider=SimpleNamespace(
            is_mock=False,
            is_available=False,
            health=lambda: False,
            unavailable_reason="no main-agent transport",
        ),
        list_tasks=lambda: [],
        health=lambda: False,
    )
    page = DelegationPage(_provider(delegation=manager))
    qtbot.addWidget(page)

    assert _pill(page).text() == "UNAVAILABLE"
    assert "no main-agent transport" in "\n".join(
        label.text() for label in page.findChildren(QLabel)
    )


# -- gaming page ------------------------------------------------------------


def test_gaming_page_without_services_is_unavailable(qtbot) -> None:
    page = GamingPage()
    qtbot.addWidget(page)

    assert page.objectName() == "GamingPage"
    assert _pill(page).text() == "UNAVAILABLE"
    assert _pill(page).tone() == "unavailable"
    assert "No Core services are connected" in "\n".join(_items(page, "GamingStateList"))


def test_gaming_page_never_shows_mock_capture_as_active(qtbot) -> None:
    manager = SimpleNamespace(
        selected_window="Game",
        foreground_window="Game",
        capture_state="active",
        is_action_allowed=lambda: True,
        list_episodes=lambda: [],
    )
    session = SimpleNamespace(
        is_mock=True,
        is_available=True,
        unavailable_reason="",
        delivered_actions=lambda: [],
    )
    page = GamingPage(view_model=GamingViewModel(_services(gaming_manager=manager), session))
    qtbot.addWidget(page)

    assert _pill(page).text() == "UNAVAILABLE"
    assert "MOCK gaming session" in "\n".join(label.text() for label in page.findChildren(QLabel))


def test_gaming_page_real_session_and_refresh(qtbot) -> None:
    manager = SimpleNamespace(
        selected_window="Game",
        foreground_window="Game",
        capture_state="off",
        is_action_allowed=lambda: False,
        list_episodes=lambda: [],
    )
    session = SimpleNamespace(
        is_mock=False,
        is_available=True,
        unavailable_reason="",
        delivered_actions=lambda: [],
    )
    page = GamingPage(view_model=GamingViewModel(_services(gaming_manager=manager), session))
    qtbot.addWidget(page)

    assert _pill(page).text() == "OPERATIONAL"
    assert "Capture state: off" in "\n".join(_items(page, "GamingStateList"))

    manager.capture_state = "active"
    page.refresh()
    assert "Capture state: active" in "\n".join(_items(page, "GamingStateList"))


# -- main window navigation -------------------------------------------------


def test_new_destinations_are_implemented(qtbot, store, data_dir) -> None:
    by_id = {item.id: item for item in DESTINATIONS}
    for page_id, phase in (
        ("voice", "Phase 9"),
        ("delegation", "Phase 12"),
        ("gaming", "Phase 14"),
    ):
        assert by_id[page_id].implemented is True
        assert by_id[page_id].phase == phase
        assert destination(page_id) is by_id[page_id]

    # Existing destinations must remain intact.
    assert {
        "command_centre",
        "resident_ai",
        "agent_activity",
        "approvals",
        "projects",
        "automation",
        "workflows",
        "experience_learning",
        "model_manager",
        "system_monitor",
        "settings",
    } <= set(by_id)


def test_main_window_builds_new_pages_without_services(qtbot, store) -> None:
    window = MainWindow(store, Settings(), provider=MockStateProvider())
    qtbot.addWidget(window)

    for page_id in ("voice", "delegation", "gaming"):
        page = window.page(page_id)
        assert page is not None
        assert window.nav_button(page_id).isEnabled()
        assert not isinstance(page, PlannedPage)
        assert page.objectName() == "UnavailablePage"


def test_main_window_constructs_new_pages_when_services_exist(qtbot, store, data_dir) -> None:
    provider = MockStateProvider()
    provider.services = build_default_services(db_path=data_dir / "orion.db")
    window = MainWindow(store, Settings(), provider=provider)
    qtbot.addWidget(window)

    assert isinstance(window.page("voice"), VoicePage)
    assert isinstance(window.page("delegation"), DelegationPage)
    assert isinstance(window.page("gaming"), GamingPage)
    # CoreServices may wire mock subsystems; whichever state is real, the pill
    # must use an honest label rather than a fabricated "CONNECTED".
    for page_id in ("voice", "delegation", "gaming"):
        assert _pill(window.page(page_id)).text() in {"UNAVAILABLE", "MOCK", "OPERATIONAL"}
