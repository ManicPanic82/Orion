"""Settings destination: storage facts, Core connection, lifecycle, login startup.

Only controls with real effects appear here: the login autostart toggle reflects
the registry rather than assuming it worked. Connection and persistence rows
report facts the running application actually knows; when no provider is supplied
or a provider does not report Core mode, nothing is presented as connected.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from orion import PHASE_LABEL, __version__
from orion.config.paths import app_data_dir
from orion.config.settings import SCHEMA_VERSION, Settings
from orion.config.store import SettingsStore
from orion.startup import StartupController, StartupStatus
from orion.ui.widgets.card import Card
from orion.ui.widgets.mock_badge import MockBadge

__all__ = ["SettingsPage"]


def _provider_facts(provider: object | None) -> tuple[str, str, str, bool]:
    """Derive display facts from the injected provider, never from intentions.

    The provider is duck-typed because tests and remote clients share the same
    presentation contract. Missing attributes are reported as *not reported*,
    never as an operational state.
    """
    if provider is None:
        return (
            "No state provider reported; assistant state is unavailable.",
            "Not reported",
            "Not reported",
            True,
        )

    mode = getattr(provider, "mode", None)
    is_mock = getattr(provider, "is_mock", None)
    if mode == "embedded":
        connection = "Orion Core in this process (embedded); no network hop."
    elif mode == "remote":
        connection = "Orion Core client configured over the authenticated loopback API (remote)."
    else:
        connection = "Mock state provider — no Orion Core connection."
    mode_text = mode if mode in ("embedded", "remote") else "Not reported by this provider"

    if is_mock is True:
        inference = "Deterministic mock — no model inference; the assistant is not model-driven."
    elif is_mock is False:
        inference = "Provider reports real model inference."
    else:
        inference = "Not reported by this provider"
    # Preserve the mock marker unless the provider explicitly says it is real.
    show_mock_badge = is_mock is not False
    return connection, mode_text, inference, show_mock_badge


class SettingsPage(QWidget):
    """Read-only diagnostics plus the startup control."""

    def __init__(
        self,
        store: SettingsStore,
        settings: Settings,
        startup: StartupController | None = None,
        parent: QWidget | None = None,
        *,
        provider: object | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsPage")
        self._store = store
        self._settings = settings
        self._startup = startup
        self._provider = provider
        self._startup_checkbox: QCheckBox | None = None
        self._startup_note: QLabel | None = None
        self._startup_error: QLabel | None = None
        self._connection_status: QLabel | None = None
        self._connection_mode: QLabel | None = None
        self._inference_status: QLabel | None = None
        self._mock_badge: MockBadge | None = None

        # The diagnostics cards exceed a small desktop window. A scroll area
        # keeps them at their natural height instead of letting Qt squash the
        # labels into unreadable slivers.
        self.setStyleSheet(
            "QScrollArea#SettingsScroll { background: transparent; border: none; } "
            "QWidget#SettingsScrollContent { background: transparent; }"
        )
        scroll = QScrollArea(self)
        scroll.setObjectName("SettingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(scroll)
        content.setObjectName("SettingsScrollContent")
        scroll.setWidget(content)

        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)

        outer = QVBoxLayout(content)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Settings", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Interface preferences live in a versioned JSON document; assistant state "
            "lives in the Core SQLite database. The rows below report what this "
            "window is actually connected to, not planned functionality.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        connection, mode, inference, show_mock_badge = _provider_facts(provider)
        runtime = Card("Core and assistant", None, self)
        runtime.add_widget(
            self._value_row("Core connection", connection, runtime, value_name="CoreConnection")
        )
        runtime.add_widget(self._value_row("Core mode", mode, runtime, value_name="CoreMode"))
        runtime.add_widget(
            self._value_row("Inference", inference, runtime, value_name="InferenceStatus")
        )
        outer.addWidget(runtime)
        self._connection_status = runtime.findChild(QLabel, "CoreConnection")
        self._connection_mode = runtime.findChild(QLabel, "CoreMode")
        self._inference_status = runtime.findChild(QLabel, "InferenceStatus")

        storage = Card("Storage", None, self)
        storage.add_widget(
            self._value_row(
                "Settings file",
                f"Versioned JSON, schema {SCHEMA_VERSION} — {store.path}",
                storage,
            )
        )
        storage.add_widget(
            self._value_row(
                "Assistant state",
                "SQLite — tasks, memory, experiences, permissions, learning "
                f"(configured at {app_data_dir() / 'orion.db'})",
                storage,
            )
        )
        storage.add_widget(self._value_row("Data directory", str(app_data_dir()), storage))
        outer.addWidget(storage)

        lifecycle = Card("Window and lifecycle", None, self)
        lifecycle_body = QLabel(
            "Closing the window minimises Orion to the notification area, and the "
            "process keeps running. If Windows reports no notification area, closing "
            "exits instead, so Orion can never become unreachable. Quit from the tray "
            "menu, or press Ctrl+Q while the window is open. Launching Orion again "
            "always brings the window back.",
            lifecycle,
        )
        lifecycle_body.setWordWrap(True)
        lifecycle.add_widget(lifecycle_body)
        outer.addWidget(lifecycle)

        if startup is not None:
            outer.addWidget(self._build_startup_card(startup))

        about = Card("About", None, self)
        badge = MockBadge(about)
        badge.setVisible(show_mock_badge)
        about.add_header_widget(badge)
        self._mock_badge = badge
        about.add_widget(self._value_row("Version", __version__, about))
        about.add_widget(self._value_row("Stage", PHASE_LABEL, about))
        note = QLabel(
            "The Core pipeline for objectives, tasks, permissions, memory and experiences "
            "is real and durable. Planning and inference remain deterministic mocks until "
            "a real provider is injected; no model, trainer, automation target or network "
            "integration is configured by default.",
            about,
        )
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        about.add_widget(note)
        outer.addWidget(about)

        outer.addStretch(1)

    # -- startup ----------------------------------------------------------

    def _build_startup_card(self, startup: StartupController) -> Card:
        card = Card("Startup", None, self)

        checkbox = QCheckBox("Start Orion when I sign in", card)
        checkbox.setChecked(startup.status().desired)
        checkbox.toggled.connect(self._on_startup_toggled)
        card.add_widget(checkbox)
        self._startup_checkbox = checkbox

        command = QLabel(startup.registration.command, card)
        command.setProperty("role", "mono")
        command.setWordWrap(True)
        command.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.add_widget(command)

        note = QLabel("", card)
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        card.add_widget(note)
        self._startup_note = note

        error = QLabel("", card)
        error.setProperty("role", "muted")
        error.setProperty("tone", "danger")
        error.setWordWrap(True)
        error.setVisible(False)
        card.add_widget(error)
        self._startup_error = error

        self.refresh_startup()
        return card

    def _on_startup_toggled(self, checked: bool) -> None:
        if self._startup is None:
            return
        status = self._startup.set_enabled(checked)
        if status.desired != checked and self._startup_checkbox is not None:
            checkbox = self._startup_checkbox
            checkbox.blockSignals(True)
            checkbox.setChecked(status.desired)
            checkbox.blockSignals(False)
        self._render_startup(status)

    def refresh_startup(self) -> None:
        if self._startup is None:
            return
        self._render_startup(self._startup.status())

    def _render_startup(self, status: StartupStatus) -> None:
        if (
            self._startup_checkbox is not None
            and self._startup_checkbox.isChecked() != status.desired
        ):
            self._startup_checkbox.blockSignals(True)
            self._startup_checkbox.setChecked(status.desired)
            self._startup_checkbox.blockSignals(False)

        if self._startup_note is not None:
            self._startup_note.setText(status.note)

        if self._startup_error is not None:
            self._startup_error.setText(status.error or "")
            self._startup_error.setVisible(bool(status.error))

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _value_row(
        label: str, value: str, parent: QWidget, *, value_name: str | None = None
    ) -> QWidget:
        row = QWidget(parent)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        name = QLabel(label, row)
        name.setProperty("role", "muted")
        layout.addWidget(name)

        text = QLabel(value, row)
        if value_name is not None:
            text.setObjectName(value_name)
        text.setProperty("role", "mono")
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        return row

    # -- test helpers -----------------------------------------------------

    def startup_checkbox(self) -> QCheckBox | None:
        return self._startup_checkbox

    def startup_note(self) -> str:
        return self._startup_note.text() if self._startup_note is not None else ""

    def connection_summary(self) -> str:
        """Visible Core/inference facts, for diagnostics and tests."""
        return "\n".join(
            label.text()
            for label in (self._connection_status, self._connection_mode, self._inference_status)
            if label is not None
        )

    def mock_badge_visible(self) -> bool:
        """Whether the MOCK marker is explicitly shown on this page."""
        return self._mock_badge is not None and not self._mock_badge.isHidden()
