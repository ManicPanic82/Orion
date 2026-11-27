"""Delegation (Phase 12): main-agent handoffs recorded by Core."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from orion.ui.viewmodels.delegation_vm import DelegationSnapshot, DelegationViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["DelegationPage"]

_STATUS = {
    "MOCK": ("MOCK", "mock"),
    "OPERATIONAL": ("OPERATIONAL", "operational"),
}


class DelegationPage(QWidget):
    """Read-only delegation list; no handoff can be submitted from this page."""

    def __init__(
        self,
        provider: Any = None,
        view_model: DelegationViewModel | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("DelegationPage")
        self._vm = view_model or DelegationViewModel.from_provider(provider)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Delegation", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Tasks handed to the configured main agent. This page cannot submit, cancel or "
            "approve work.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        status_card = Card("Delegation provider", "Adapter wiring reported by Orion Core.", self)
        self._status_pill = StatusPill("UNAVAILABLE", "unavailable", status_card)
        status_card.add_header_widget(self._status_pill)
        self._status_text = QLabel("", status_card)
        self._status_text.setProperty("role", "muted")
        self._status_text.setWordWrap(True)
        status_card.add_widget(self._status_text)
        outer.addWidget(status_card)

        tasks_card = Card("Delegation tasks", "Recorded handoffs, results and artifacts.", self)
        self._tasks_list = self._read_only_list(tasks_card, "DelegationTasksList")
        outer.addWidget(tasks_card)

        refresh_row = QHBoxLayout()
        refresh_row.addStretch(1)
        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.setObjectName("RefreshButton")
        self._refresh_button.clicked.connect(self.refresh)
        refresh_row.addWidget(self._refresh_button, 0)
        outer.addLayout(refresh_row)

        self.refresh()

    # -- display -----------------------------------------------------------

    @staticmethod
    def _read_only_list(card: Card, object_name: str) -> QListWidget:
        widget = QListWidget(card)
        widget.setObjectName(object_name)
        widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        card.add_widget(widget)
        return widget

    @staticmethod
    def _fill(widget: QListWidget, rows: tuple[str, ...], empty_text: str) -> None:
        widget.clear()
        for text in rows or (empty_text,):
            widget.addItem(QListWidgetItem(text))

    def refresh(self) -> None:
        snapshot: DelegationSnapshot = self._vm.snapshot()
        text, tone = _STATUS.get(snapshot.status, ("UNAVAILABLE", "unavailable"))
        self._status_pill.setText(text)
        self._status_pill.set_tone(tone)
        self._status_text.setText(snapshot.reason or "Delegation provider is connected to Core.")
        self._fill(
            self._tasks_list,
            tuple(row.display() for row in snapshot.tasks),
            "No delegations have been recorded."
            if snapshot.status != "UNAVAILABLE"
            else snapshot.reason,
        )
