"""Workflows (Phase 13): inspected procedures and goals from Core."""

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

from orion.ui.viewmodels.workflows_vm import WorkflowsViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["WorkflowsPage"]


class WorkflowsPage(QWidget):
    """Read-only view of procedures and goals; no implied permission changes."""

    def __init__(
        self,
        provider: Any = None,
        view_model: WorkflowsViewModel | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("WorkflowsPage")
        self._vm = view_model or WorkflowsViewModel.from_provider(provider)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Workflows", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Registered procedures and goals with review, permission and budget state.", self
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        status_card = Card("Workflow manager", "Manager wiring reported by Orion Core.", self)
        self._status_pill = StatusPill("UNAVAILABLE", "unavailable", status_card)
        status_card.add_header_widget(self._status_pill)
        self._status_text = QLabel("", status_card)
        self._status_text.setProperty("role", "muted")
        self._status_text.setWordWrap(True)
        status_card.add_widget(self._status_text)
        outer.addWidget(status_card)

        procedures_card = Card(
            "Procedures", "Review state and required permissions for each version.", self
        )
        self._procedures_list = self._read_only_list(procedures_card, "ProceduresList")
        outer.addWidget(procedures_card)

        goals_card = Card("Goals", "Scope, permissions, stop conditions and budgets.", self)
        self._goals_list = self._read_only_list(goals_card, "GoalsList")
        outer.addWidget(goals_card)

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
        snapshot = self._vm.snapshot()
        self._status_pill.setText("OPERATIONAL" if snapshot.available else "UNAVAILABLE")
        self._status_pill.set_tone("operational" if snapshot.available else "unavailable")
        self._status_text.setText(snapshot.reason or "Workflow manager is connected to Core.")
        self._fill(
            self._procedures_list,
            tuple(row.display() for row in snapshot.procedures),
            "No procedures are registered." if snapshot.available else snapshot.reason,
        )
        self._fill(
            self._goals_list,
            tuple(row.display() for row in snapshot.goals),
            "No goals are registered." if snapshot.available else snapshot.reason,
        )
