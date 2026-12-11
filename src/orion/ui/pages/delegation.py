"""Delegation (Phase 12): main-agent handoffs recorded by Core."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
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
            "Tasks handed to the configured main agent. This page cannot submit or "
            "approve work; it can refresh, cancel and verify recorded handoffs.",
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
        self._tasks_list = self._read_only_list(tasks_card, "DelegationTasksList", selectable=True)
        outer.addWidget(tasks_card)

        task_actions = QHBoxLayout()
        task_actions.setSpacing(8)
        self._refresh_task_button = self._task_button(
            "Refresh selected", "RefreshDelegationButton", task_actions
        )
        self._cancel_task_button = self._task_button(
            "Cancel selected", "CancelDelegationButton", task_actions
        )
        self._verify_task_button = self._task_button(
            "Verify selected", "VerifyDelegationButton", task_actions
        )
        task_actions.addStretch(1)
        outer.addLayout(task_actions)

        self._task_message = QLabel("", self)
        self._task_message.setObjectName("DelegationActionMessage")
        self._task_message.setProperty("role", "muted")
        self._task_message.setWordWrap(True)
        outer.addWidget(self._task_message)

        submit_card = Card(
            "Submit handoff",
            "Sent through the delegation provider, which inherits the Core permission gateway.",
            self,
        )
        self._handoff_objective = QLineEdit(submit_card)
        self._handoff_objective.setObjectName("HandoffObjectiveInput")
        self._handoff_objective.setPlaceholderText("Objective for the main agent")
        submit_card.add_widget(self._handoff_objective)
        self._handoff_workspace = QLineEdit(submit_card)
        self._handoff_workspace.setObjectName("HandoffWorkspaceInput")
        self._handoff_workspace.setPlaceholderText("Allowed workspace (optional)")
        submit_card.add_widget(self._handoff_workspace)
        self._handoff_approval = QLineEdit(submit_card)
        self._handoff_approval.setObjectName("HandoffApprovalInput")
        self._handoff_approval.setPlaceholderText("Approval id (optional, from Approvals)")
        submit_card.add_widget(self._handoff_approval)
        self._submit_handoff_button = QPushButton("Submit handoff", submit_card)
        self._submit_handoff_button.setObjectName("SubmitHandoffButton")
        self._submit_handoff_button.clicked.connect(self._on_submit_handoff)
        submit_card.add_widget(self._submit_handoff_button)
        outer.addWidget(submit_card)

        self._tasks_list.currentItemChanged.connect(self._update_task_buttons)
        self._refresh_task_button.clicked.connect(lambda: self._task_action(self._vm.progress_task))
        self._cancel_task_button.clicked.connect(lambda: self._task_action(self._vm.cancel_task))
        self._verify_task_button.clicked.connect(lambda: self._task_action(self._vm.verify_task))
        self._update_task_buttons()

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

    def _task_button(self, text: str, object_name: str, layout: QHBoxLayout) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        button.setEnabled(False)
        layout.addWidget(button, 0)
        return button

    def _selected_task_id(self) -> str:
        item = self._tasks_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _update_task_buttons(self, *_args: object) -> None:
        selected = bool(self._selected_task_id())
        for button in (
            self._refresh_task_button,
            self._cancel_task_button,
            self._verify_task_button,
        ):
            button.setEnabled(selected)

    def _task_action(self, call) -> None:
        task_id = self._selected_task_id()
        if not task_id:
            return
        self._task_message.setText(call(task_id))
        self.refresh()

    def _on_submit_handoff(self) -> None:
        self._task_message.setText(
            self._vm.submit_handoff(
                self._handoff_objective.text(),
                self._handoff_workspace.text(),
                self._handoff_approval.text(),
            )
        )
        self.refresh()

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
            tuple(row.task_id for row in snapshot.tasks),
        )
        self._update_task_buttons()

    # -- test helpers -----------------------------------------------------

    def task_message_text(self) -> str:
        return self._task_message.text()

    def refresh_task_button(self) -> QPushButton:
        return self._refresh_task_button

    def cancel_task_button(self) -> QPushButton:
        return self._cancel_task_button

    def verify_task_button(self) -> QPushButton:
        return self._verify_task_button

    def handoff_objective_input(self) -> QLineEdit:
        return self._handoff_objective

    def handoff_workspace_input(self) -> QLineEdit:
        return self._handoff_workspace

    def handoff_approval_input(self) -> QLineEdit:
        return self._handoff_approval

    def submit_handoff_button(self) -> QPushButton:
        return self._submit_handoff_button
