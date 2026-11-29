"""Runtime wiring found during GUI testing: Core startup and page refresh."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QLabel, QListWidget

from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.main_window import MainWindow


def _window(qtbot, store: SettingsStore, data_dir: Path) -> tuple[MainWindow, CoreStateProvider]:
    provider = CoreStateProvider(
        core=OrionCore(services=build_default_services(db_path=data_dir / "orion.db"))
    )
    window = MainWindow(store, Settings(), provider=provider)
    qtbot.addWidget(window)
    return window, provider


def test_bootstrap_starts_and_stops_core(qtbot, store: SettingsStore, data_dir: Path) -> None:
    window, provider = _window(qtbot, store, data_dir)
    window.start_provider()
    qtbot.waitUntil(lambda: provider.core.state.value == "ready" and provider._started)
    assert provider.core.state.value == "ready"
    window.stop_provider()
    assert provider.core.state.value == "stopped"


def test_navigation_refreshes_authoritative_pages(
    qtbot, store: SettingsStore, data_dir: Path
) -> None:
    window, provider = _window(qtbot, store, data_dir)
    window.start_provider()
    try:
        command_centre = window.page("command_centre")
        command_centre.composer().setPlainText("echo hello")
        qtbot.waitUntil(command_centre.submit_button().isEnabled)
        command_centre.submit_button().click()
        qtbot.waitUntil(lambda: len(provider.core.services.task_manager.list_tasks()) == 1)
        qtbot.waitUntil(
            lambda: provider.core.services.task_manager.list_tasks()[0].state.value
            == "awaiting_approval"
        )
        proposed = provider.core.services.task_manager.list_tasks()[0]
        provider.core.approve_task(proposed.task_id, proposed.plan_hash)
        qtbot.waitUntil(
            lambda: provider.core.services.task_manager.list_tasks()[0].state.value
            in {"completed", "failed"}
        )
        assert len(provider.core.services.task_manager.list_tasks()) == 1

        # Pages are constructed before the task existed; activation must reload.
        window.show_page("agent_activity")
        activity_text = "\n".join(
            item.text()
            for list_widget in window.page("agent_activity").findChildren(QListWidget)
            for item in [list_widget.item(i) for i in range(list_widget.count())]
        )
        assert "COMPLETED" in activity_text

        window.show_page("experience_learning")
        learning_text = "\n".join(
            item.text()
            for list_widget in window.page("experience_learning").findChildren(QListWidget)
            for item in [list_widget.item(i) for i in range(list_widget.count())]
        )
        assert "outcome=" in learning_text
    finally:
        window.stop_provider()


def test_command_centre_has_no_stale_phase1_copy(
    qtbot, store: SettingsStore, data_dir: Path
) -> None:
    window, _provider = _window(qtbot, store, data_dir)
    page = window.page("command_centre")
    labels = "\n".join(label.text() for label in page.findChildren(QLabel))
    for stale in (
        "executes nothing",
        "Nothing here has executed",
        "task engine arrives in Phase 4",
        "recorded locally as simulated",
    ):
        assert stale not in labels


def test_refresh_removes_empty_state_labels(qtbot, store: SettingsStore, data_dir: Path) -> None:
    window, provider = _window(qtbot, store, data_dir)
    window.start_provider()
    try:
        page = window.page("command_centre")
        qtbot.waitUntil(
            lambda: any(
                label.text() == "No objectives yet. Submit one below to create a task."
                for label in page.findChildren(QLabel)
            )
        )
        page.composer().setPlainText("echo hello")
        qtbot.waitUntil(page.submit_button().isEnabled)
        page.submit_button().click()
        qtbot.waitUntil(lambda: len(provider.core.services.task_manager.list_tasks()) == 1)
        qtbot.waitUntil(
            lambda: not any(
                label.text().startswith("No objectives yet") for label in page.findChildren(QLabel)
            )
        )
        assert len(provider.core.services.task_manager.list_tasks()) == 1
        assert not any(
            label.text().startswith("No objectives yet") for label in page.findChildren(QLabel)
        )
        qtbot.waitUntil(
            lambda: not any(
                label.text().startswith("No events recorded") for label in page.findChildren(QLabel)
            )
        )
        assert not any(
            label.text().startswith("No events recorded") for label in page.findChildren(QLabel)
        )
    finally:
        window.stop_provider()
