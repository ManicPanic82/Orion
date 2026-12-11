"""Workflows (Phase 13): inspected procedures and goals from Core."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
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
        self._procedures_list = self._read_only_list(
            procedures_card, "ProceduresList", selectable=True
        )
        outer.addWidget(procedures_card)

        procedure_actions = QHBoxLayout()
        procedure_actions.setSpacing(8)
        self._approve_procedure_button = self._action_button(
            "Approve procedure", "ApproveProcedureButton", procedure_actions
        )
        self._reject_procedure_button = self._action_button(
            "Reject procedure", "RejectProcedureButton", procedure_actions
        )
        self._revoke_procedure_button = self._action_button(
            "Revoke procedure", "RevokeProcedureButton", procedure_actions
        )
        procedure_actions.addStretch(1)
        outer.addLayout(procedure_actions)

        goals_card = Card("Goals", "Scope, permissions, stop conditions and budgets.", self)
        self._goals_list = self._read_only_list(goals_card, "GoalsList", selectable=True)
        outer.addWidget(goals_card)

        goal_actions = QHBoxLayout()
        goal_actions.setSpacing(8)
        self._pause_goal_button = self._action_button("Pause goal", "PauseGoalButton", goal_actions)
        self._resume_goal_button = self._action_button(
            "Resume goal", "ResumeGoalButton", goal_actions
        )
        self._disable_goal_button = self._action_button(
            "Disable goal", "DisableGoalButton", goal_actions
        )
        goal_actions.addStretch(1)
        outer.addLayout(goal_actions)

        self._action_message = QLabel("", self)
        self._action_message.setObjectName("WorkflowActionMessage")
        self._action_message.setProperty("role", "muted")
        self._action_message.setWordWrap(True)
        outer.addWidget(self._action_message)

        self._procedures_list.currentItemChanged.connect(self._update_action_buttons)
        self._goals_list.currentItemChanged.connect(self._update_action_buttons)
        self._approve_procedure_button.clicked.connect(
            lambda: self._run_action(self._vm.approve_procedure, self._procedures_list)
        )
        self._reject_procedure_button.clicked.connect(
            lambda: self._run_action(self._vm.reject_procedure, self._procedures_list)
        )
        self._revoke_procedure_button.clicked.connect(
            lambda: self._run_action(self._vm.revoke_procedure, self._procedures_list)
        )
        self._pause_goal_button.clicked.connect(
            lambda: self._run_action(self._vm.pause_goal, self._goals_list)
        )
        self._resume_goal_button.clicked.connect(
            lambda: self._run_action(self._vm.resume_goal, self._goals_list)
        )
        self._disable_goal_button.clicked.connect(
            lambda: self._run_action(self._vm.disable_goal, self._goals_list)
        )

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
    def _read_only_list(card: Card, object_name: str, *, selectable: bool = False) -> QListWidget:
        widget = QListWidget(card)
        widget.setObjectName(object_name)
        widget.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
            if selectable
            else QAbstractItemView.SelectionMode.NoSelection
        )
        card.add_widget(widget)
        return widget

    @staticmethod
    def _fill(
        widget: QListWidget,
        rows: tuple[str, ...],
        empty_text: str,
        identifiers: tuple[str, ...] = (),
    ) -> None:
        widget.clear()
        if not rows:
            widget.addItem(QListWidgetItem(empty_text))
            return
        for index, text in enumerate(rows):
            item = QListWidgetItem(text)
            if index < len(identifiers):
                item.setData(Qt.ItemDataRole.UserRole, identifiers[index])
            widget.addItem(item)

    def _action_button(self, text: str, object_name: str, layout: QHBoxLayout) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        button.setEnabled(False)
        layout.addWidget(button, 0)
        return button

    @staticmethod
    def _selected_id(widget: QListWidget) -> str:
        item = widget.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _update_action_buttons(self, *_args: object) -> None:
        procedure = bool(self._selected_id(self._procedures_list))
        goal = bool(self._selected_id(self._goals_list))
        for button in (
            self._approve_procedure_button,
            self._reject_procedure_button,
            self._revoke_procedure_button,
        ):
            button.setEnabled(procedure)
        for button in (
            self._pause_goal_button,
            self._resume_goal_button,
            self._disable_goal_button,
        ):
            button.setEnabled(goal)

    def _run_action(self, call, widget: QListWidget) -> None:
        target = self._selected_id(widget)
        if not target:
            return
        self._action_message.setText(call(target))
        self.refresh()

    def refresh(self) -> None:
        snapshot = self._vm.snapshot()
        self._status_pill.setText("OPERATIONAL" if snapshot.available else "UNAVAILABLE")
        self._status_pill.set_tone("operational" if snapshot.available else "unavailable")
        self._status_text.setText(snapshot.reason or "Workflow manager is connected to Core.")
        self._fill(
            self._procedures_list,
            tuple(row.display() for row in snapshot.procedures),
            "No procedures are registered." if snapshot.available else snapshot.reason,
            tuple(row.procedure_id for row in snapshot.procedures),
        )
        self._fill(
            self._goals_list,
            tuple(row.display() for row in snapshot.goals),
            "No goals are registered." if snapshot.available else snapshot.reason,
            tuple(row.goal_id for row in snapshot.goals),
        )
        self._update_action_buttons()

    # -- test helpers -----------------------------------------------------

    def action_message_text(self) -> str:
        return self._action_message.text()

    def approve_procedure_button(self) -> QPushButton:
        return self._approve_procedure_button

    def reject_procedure_button(self) -> QPushButton:
        return self._reject_procedure_button

    def pause_goal_button(self) -> QPushButton:
        return self._pause_goal_button

    def resume_goal_button(self) -> QPushButton:
        return self._resume_goal_button
