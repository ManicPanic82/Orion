"""Settings/About must report the state the running app actually has.

The provider doubles below are explicitly test doubles, not real Core clients.
"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QLabel, QWidget

from orion.config.settings import Settings
from orion.state.models import AppSnapshot, ComponentStatus, StatusKind
from orion.ui.main_window import MainWindow
from orion.ui.pages.settings_page import SettingsPage


class _FakeProvider:
    """Labelled test double exposing only the presentation-facing contract."""

    def __init__(self, *, mode: str | None, is_mock: bool | None) -> None:
        self.mode = mode
        self.is_mock = is_mock

    def snapshot(self) -> AppSnapshot:
        status = ComponentStatus(
            component_id="test",
            label="Test double",
            kind=StatusKind.MOCK if self.is_mock else StatusKind.OPERATIONAL,
            detail="Explicitly labelled test double; not a real Core.",
        )
        return AppSnapshot(
            agent=status, model=status, tasks=(), events=(), is_mock=bool(self.is_mock)
        )


def _all_labels(widget: QWidget) -> str:
    return "\n".join(label.text() for label in widget.findChildren(QLabel))


def test_default_page_has_no_stale_phase_claims(qtbot, store) -> None:
    page = SettingsPage(store, Settings())
    qtbot.addWidget(page)
    text = _all_labels(page)

    assert "Phase 1 persists presentation preferences only" not in text
    assert "No model runtime, agent, automation, or network access exists" not in text
    assert "Versioned JSON, schema 1" in text
    assert "SQLite" in text
    assert "tasks, memory, experiences, permissions, learning" in text
    assert "No state provider reported" in page.connection_summary()
    assert page.mock_badge_visible() is True


def test_core_backed_mock_provider_reports_core_and_mock_inference(qtbot, store) -> None:
    provider = _FakeProvider(mode="embedded", is_mock=True)
    page = SettingsPage(store, Settings(), provider=provider)
    qtbot.addWidget(page)
    summary = page.connection_summary()

    assert "Orion Core in this process (embedded)" in summary
    assert "no model inference" in summary
    assert "not model-driven" in summary
    assert "operational" not in summary.lower()
    assert page.mock_badge_visible() is True


def test_remote_real_provider_is_not_labelled_mock(qtbot, store) -> None:
    provider = _FakeProvider(mode="remote", is_mock=False)
    page = SettingsPage(store, Settings(), provider=provider)
    qtbot.addWidget(page)
    summary = page.connection_summary()

    assert "remote" in summary
    assert "authenticated loopback" in summary
    assert "real model inference" in summary
    assert page.mock_badge_visible() is False


def test_about_note_matches_the_reported_provider(qtbot, store) -> None:
    real = SettingsPage(store, Settings(), provider=_FakeProvider(mode="remote", is_mock=False))
    qtbot.addWidget(real)
    real_text = _all_labels(real)
    assert "remain deterministic mocks" not in real_text
    assert "real model inference" in real_text

    mock = SettingsPage(store, Settings(), provider=_FakeProvider(mode="embedded", is_mock=True))
    qtbot.addWidget(mock)
    assert "Deterministic mock" in _all_labels(mock)


def test_settings_rows_are_not_squashed_in_a_small_window(qtbot, store) -> None:
    page = SettingsPage(store, Settings())
    qtbot.addWidget(page)
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()

    for name in ("CoreConnection", "CoreMode", "InferenceStatus"):
        label = page.findChild(QLabel, name)
        assert label is not None
        assert label.height() >= label.minimumSizeHint().height() - 1, name


def test_main_window_passes_provider_to_settings(qtbot, store) -> None:
    provider = _FakeProvider(mode="remote", is_mock=True)
    window = MainWindow(store, Settings(), provider=provider, tray_available=lambda: False)
    qtbot.addWidget(window)
    summary = window.page("settings").connection_summary()

    assert "remote" in summary
    assert "no model inference" in summary
    assert "operational" not in summary.lower()
