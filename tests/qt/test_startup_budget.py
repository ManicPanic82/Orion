"""Deterministic startup-budget guards.

These tests do not assert wall-clock durations. They assert the structural
properties that keep launch cheap: pages are constructed on demand, Core is
started on a worker thread, Command Centre is always the Core connection driver
regardless of the last active page, and startup progress is reported from real
lifecycle state.
"""

from __future__ import annotations

import threading

from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.state.models import AppSnapshot, ComponentStatus, StatusKind
from orion.ui.main_window import MainWindow


class _RecordingProvider:
    """Minimal real-provider double that records where ``start`` ran."""

    is_mock = False
    mode = "embedded"

    def __init__(self) -> None:
        self.start_calls = 0
        self.started_on: threading.Thread | None = None

    def start(self) -> None:
        self.start_calls += 1
        self.started_on = threading.current_thread()

    def snapshot(self) -> AppSnapshot:
        status = ComponentStatus(
            component_id="test",
            label="Test",
            kind=StatusKind.OPERATIONAL,
            detail="Deterministic provider double for startup tests.",
        )
        return AppSnapshot(status, status, (), (), False)

    def subscribe_events(self, listener) -> object:
        return lambda: None


def _window(qtbot, store: SettingsStore, provider: _RecordingProvider) -> MainWindow:
    window = MainWindow(store, Settings(), provider=provider, tray_available=lambda: False)
    qtbot.addWidget(window)
    return window


def test_active_page_does_not_decide_whether_core_starts(qtbot, store: SettingsStore) -> None:
    settings = Settings()
    settings.navigation.active_page = "projects"
    provider = _RecordingProvider()
    window = MainWindow(store, settings, provider=provider, tray_available=lambda: False)
    qtbot.addWidget(window)

    assert window.built_page_ids() == ("projects",)

    window.start_provider()

    # Lazy pages must never mean a lazy Core: the Command Centre is the
    # connection driver and is created even when another page was active.
    assert "command_centre" in window.built_page_ids()
    qtbot.waitUntil(lambda: provider.start_calls == 1, timeout=3000)


def test_provider_start_runs_off_the_gui_thread(qtbot, store: SettingsStore) -> None:
    provider = _RecordingProvider()
    window = _window(qtbot, store, provider)

    window.start_provider()

    qtbot.waitUntil(lambda: provider.started_on is not None, timeout=3000)
    assert provider.started_on is not threading.main_thread()


def test_startup_progress_reports_real_phases(qtbot, store: SettingsStore) -> None:
    provider = _RecordingProvider()
    window = _window(qtbot, store, provider)
    page = window.page("command_centre")
    messages: list[str] = []
    page.startup_status_changed.connect(messages.append)

    window.start_provider()

    assert messages[0] == "Starting Orion Core…"
    assert window._startup_label.text() == "Starting Orion Core…"
    qtbot.waitUntil(
        lambda: any(message.startswith("Orion Core ready") for message in messages),
        timeout=3000,
    )
    assert window._startup_label.text().startswith("Orion Core ready")


def test_initial_refresh_is_skipped_while_start_worker_runs(
    qtbot, store: SettingsStore, monkeypatch
) -> None:
    provider = _RecordingProvider()
    window = _window(qtbot, store, provider)
    page = window.page("command_centre")
    refreshes: list[int] = []
    monkeypatch.setattr(page, "refresh", lambda: refreshes.append(1))

    window.start_provider()
    page._initial_refresh()

    assert refreshes == []
