"""Model Manager (Phase 3): model profiles and runtime state."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from orion.models.manager import ModelManager
from orion.state.models import StatusKind
from orion.ui.viewmodels.model_manager_vm import ModelManagerViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["ModelManagerPage"]


class ModelManagerPage(QWidget):
    """Shows the Model Manager's runtime status and registered profiles."""

    def __init__(self, model_manager: ModelManager | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ModelManagerPage")
        self._vm = ModelManagerViewModel(model_manager or ModelManager())

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Model Manager", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        status_card = Card("Runtime status", "Model Manager state and active profile.", self)
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._status_pill = StatusPill("DEGRADED", "degraded", status_card)
        status_row.addWidget(self._status_pill)
        status_row.addStretch(1)
        self._active_profile_label = QLabel("No profile active.", status_card)
        self._active_profile_label.setProperty("role", "muted")
        status_row.addWidget(self._active_profile_label, 1)
        status_card.add_layout(status_row)
        outer.addWidget(status_card)

        profiles_card = Card(
            "Registered profiles", "Model profiles and their base/adapter configuration.", self
        )
        self._list = QListWidget(profiles_card)
        profiles_card.add_widget(self._list)
        outer.addWidget(profiles_card)

        button_row = QHBoxLayout()
        self._load_button = QPushButton("Load selected", self)
        self._load_button.clicked.connect(self._load_selected)
        button_row.addWidget(self._load_button)
        self._unload_button = QPushButton("Unload", self)
        self._unload_button.clicked.connect(self._unload)
        button_row.addWidget(self._unload_button)
        button_row.addStretch(1)
        outer.addLayout(button_row)

        self._last_error_label = QLabel("", self)
        self._last_error_label.setProperty("role", "muted")
        self._last_error_label.setWordWrap(True)
        outer.addWidget(self._last_error_label)

        self.refresh()

    def refresh(self) -> None:
        status = self._vm.status()
        kind = StatusKind.OPERATIONAL if self._vm.is_ready else StatusKind.DEGRADED
        text = status.state.value.upper()
        if status.is_mock:
            kind = StatusKind.MOCK
            text = f"{text} (mock)"
        self._status_pill.set_status_kind(kind)
        self._status_pill.setText(text)
        self._active_profile_label.setText(
            f"Active profile: {status.active_profile_id}"
            if status.active_profile_id
            else "No active profile"
        )
        self._last_error_label.setText(status.last_error or "")
        self._list.clear()
        for profile in self._vm.profiles():
            base = profile.base_model.identity or "<unnamed base model>"
            item = QListWidgetItem(
                f"{profile.profile_id or profile.name}\n"
                f"  Base: {base} · Adapter: {profile.adapter.requirement.value}"
                + (
                    f" · quantisation: {profile.quantisation}"
                    if profile.quantisation != "none"
                    else ""
                )
            )
            item.setData(Qt.ItemDataRole.UserRole, profile.profile_id or profile.name)
            self._list.addItem(item)

    def _selected_profile_id(self) -> str | None:
        item = self._list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value) if value is not None else None

    def _load_selected(self) -> None:
        profile_id = self._selected_profile_id()
        if not profile_id:
            self._last_error_label.setText("Select a profile first.")
            return
        try:
            self._vm.load_profile(profile_id)
            self._last_error_label.setText("")
        except Exception as exc:  # pragma: no cover - UI error path
            self._last_error_label.setText(str(exc))
        self.refresh()

    def _unload(self) -> None:
        try:
            self._vm.unload()
            self._last_error_label.setText("")
        except Exception as exc:  # pragma: no cover - UI error path
            self._last_error_label.setText(str(exc))
        self.refresh()
