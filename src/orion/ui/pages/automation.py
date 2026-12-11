"""Automation (Phase 10): approved roots, allowlists and execution audit."""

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

from orion.ui.viewmodels.automation_vm import AutomationViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["AutomationPage"]


class AutomationPage(QWidget):
    """Read-only view of the optional automation service on Core."""

    def __init__(
        self,
        provider: Any = None,
        view_model: AutomationViewModel | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("AutomationPage")
        self._vm = view_model or AutomationViewModel.from_provider(provider)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Automation", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Approved execution scope and recorded audit. No command can be launched here.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        status_card = Card("Service state", "Automation wiring reported by Orion Core.", self)
        self._status_pill = StatusPill("UNAVAILABLE", "unavailable", status_card)
        status_card.add_header_widget(self._status_pill)
        self._status_text = QLabel("", status_card)
        self._status_text.setProperty("role", "muted")
        self._status_text.setWordWrap(True)
        status_card.add_widget(self._status_text)
        outer.addWidget(status_card)

        roots_card = Card("Approved roots", "Workspace roots the executor may touch.", self)
        self._roots_list = self._read_only_list(roots_card, "ApprovedRootsList")
        outer.addWidget(roots_card)

        allowlist_card = Card(
            "Executable allowlist", "Only these executables may be resolved for execution.", self
        )
        self._allowlist = self._read_only_list(allowlist_card, "ExecutableAllowlist")
        outer.addWidget(allowlist_card)

        audit_card = Card("Execution audit", "Records exposed by the automation service.", self)
        self._audit_list = self._read_only_list(audit_card, "ExecutionAuditList")
        outer.addWidget(audit_card)

        approvals_card = Card(
            "Automation approvals",
            "Pending Permission Gateway decisions for automation.execute.",
            self,
        )
        self._approvals_list = self._read_only_list(
            approvals_card, "AutomationApprovalsList", selectable=True
        )
        outer.addWidget(approvals_card)

        approval_actions = QHBoxLayout()
        approval_actions.setSpacing(8)
        self._approve_button = self._action_button(
            "Approve selected", "ApproveAutomationButton", approval_actions
        )
        self._deny_button = self._action_button(
            "Deny selected", "DenyAutomationButton", approval_actions
        )
        approval_actions.addStretch(1)
        outer.addLayout(approval_actions)

        self._approval_message = QLabel("", self)
        self._approval_message.setObjectName("AutomationApprovalMessage")
        self._approval_message.setProperty("role", "muted")
        self._approval_message.setWordWrap(True)
        outer.addWidget(self._approval_message)

        self._approvals_list.currentItemChanged.connect(self._update_approval_buttons)
        self._approve_button.clicked.connect(lambda: self._decide(self._vm.approve))
        self._deny_button.clicked.connect(lambda: self._decide(self._vm.deny))
        self._update_approval_buttons()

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

    def _selected_approval_id(self) -> str:
        item = self._approvals_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _update_approval_buttons(self, *_args: object) -> None:
        selected = bool(self._selected_approval_id())
        self._approve_button.setEnabled(selected)
        self._deny_button.setEnabled(selected)

    def _decide(self, call) -> None:
        approval_id = self._selected_approval_id()
        if not approval_id:
            return
        self._approval_message.setText(call(approval_id))
        self.refresh()

    def refresh(self) -> None:
        snapshot = self._vm.snapshot()
        self._status_pill.setText("OPERATIONAL" if snapshot.available else "UNAVAILABLE")
        self._status_pill.set_tone("operational" if snapshot.available else "unavailable")
        self._status_text.setText(snapshot.reason or "Automation service is connected to Core.")
        self._fill(
            self._roots_list,
            snapshot.approved_roots,
            "No approved roots are configured." if snapshot.available else snapshot.reason,
        )
        self._fill(
            self._allowlist,
            snapshot.allowed_executables,
            "No executables are allowlisted." if snapshot.available else snapshot.reason,
        )
        audit_rows = snapshot.audit
        audit_empty = snapshot.audit_status or (
            "No execution records have been recorded." if snapshot.available else snapshot.reason
        )
        self._fill(self._audit_list, audit_rows, audit_empty)
        self._fill(
            self._approvals_list,
            tuple(row.display() for row in snapshot.approvals),
            "No automation approvals are pending.",
            tuple(row.approval_id for row in snapshot.approvals),
        )
        self._update_approval_buttons()

    # -- test helpers -----------------------------------------------------

    def approval_message_text(self) -> str:
        return self._approval_message.text()

    def approve_button(self) -> QPushButton:
        return self._approve_button

    def deny_button(self) -> QPushButton:
        return self._deny_button
