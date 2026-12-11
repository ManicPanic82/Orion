"""Approvals (Phase 5): real Permission Gateway decisions and grants."""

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

from orion.ui.viewmodels.approvals_vm import ApprovalRow, ApprovalsViewModel, GrantRow
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["ApprovalsPage"]

_EMPTY_APPROVALS = "No approval requests recorded by the gateway."
_EMPTY_GRANTS = "No permission grants recorded by the gateway."
_EMPTY_AUDIT = "No audit records recorded by the gateway."


class ApprovalsPage(QWidget):
    """Lists gateway-backed approvals and grants; actions call the gateway."""

    def __init__(
        self,
        provider: Any = None,
        view_model: ApprovalsViewModel | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ApprovalsPage")
        self._vm = view_model or ApprovalsViewModel.from_provider(provider)
        self._approvals: dict[str, ApprovalRow] = {}
        self._grants: dict[str, GrantRow] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Approvals", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Real approval requests and grants. Nothing on this page is simulated.", self
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        status_card = Card(
            "Permission Gateway", "Authoritative policy state from Orion Core.", self
        )
        self._status_pill = StatusPill("UNAVAILABLE", "unavailable", status_card)
        status_card.add_header_widget(self._status_pill)
        self._status_text = QLabel("", status_card)
        self._status_text.setProperty("role", "muted")
        self._status_text.setWordWrap(True)
        status_card.add_widget(self._status_text)
        outer.addWidget(status_card)

        approvals_card = Card(
            "Approval requests",
            "Pending, approved, denied, consumed, revoked and expired requests.",
            self,
        )
        self._approvals_list = QListWidget(approvals_card)
        self._approvals_list.setObjectName("ApprovalsList")
        self._approvals_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._approvals_list.currentItemChanged.connect(self._on_approval_selected)
        approvals_card.add_widget(self._approvals_list)
        outer.addWidget(approvals_card)

        approval_actions = QHBoxLayout()
        approval_actions.setSpacing(8)
        self._approve_button = self._action_button("Approve", "ApproveButton", approval_actions)
        self._deny_button = self._action_button("Deny", "DenyButton", approval_actions)
        self._revoke_button = self._action_button(
            "Revoke approval", "RevokeApprovalButton", approval_actions
        )
        approval_actions.addStretch(1)
        outer.addLayout(approval_actions)

        grants_card = Card("Permission grants", "Active and revoked grants from the gateway.", self)
        self._grants_list = QListWidget(grants_card)
        self._grants_list.setObjectName("GrantsList")
        self._grants_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._grants_list.currentItemChanged.connect(self._on_grant_selected)
        grants_card.add_widget(self._grants_list)
        outer.addWidget(grants_card)

        grant_actions = QHBoxLayout()
        grant_actions.setSpacing(8)
        self._revoke_grant_button = self._action_button(
            "Revoke grant", "RevokeGrantButton", grant_actions
        )
        grant_actions.addStretch(1)
        outer.addLayout(grant_actions)

        audit_card = Card(
            "Audit trail",
            "Most recent Permission Gateway decisions, newest first.",
            self,
        )
        self._audit_list = QListWidget(audit_card)
        self._audit_list.setObjectName("AuditList")
        self._audit_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        audit_card.add_widget(self._audit_list)
        outer.addWidget(audit_card)

        self._message = QLabel("", self)
        self._message.setObjectName("ActionMessage")
        self._message.setProperty("role", "muted")
        self._message.setWordWrap(True)
        outer.addWidget(self._message)

        refresh_row = QHBoxLayout()
        refresh_row.addStretch(1)
        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.setObjectName("RefreshButton")
        self._refresh_button.clicked.connect(self.refresh)
        refresh_row.addWidget(self._refresh_button, 0)
        outer.addLayout(refresh_row)

        self._selected_approval = ""
        self._selected_grant = ""
        self._approve_button.clicked.connect(self._on_approve)
        self._deny_button.clicked.connect(self._on_deny)
        self._revoke_button.clicked.connect(self._on_revoke_approval)
        self._revoke_grant_button.clicked.connect(self._on_revoke_grant)
        self.refresh()

    # -- display -----------------------------------------------------------

    def refresh(self) -> None:
        snapshot = self._vm.snapshot()
        self._status_pill.setText("CONNECTED" if snapshot.available else "UNAVAILABLE")
        self._status_pill.set_tone("operational" if snapshot.available else "unavailable")
        if snapshot.available:
            detail = f"Autonomy mode: {snapshot.mode or 'unknown'}"
            if snapshot.paused:
                detail += " · EMERGENCY PAUSE ACTIVE"
            detail += f" · {snapshot.audit_count} audit records"
            self._status_text.setText(detail)
        else:
            self._status_text.setText(snapshot.error)

        if snapshot.error:
            self._message.setText(snapshot.error)

        self._approvals = {row.approval_id: row for row in snapshot.approvals}
        self._grants = {row.grant_id: row for row in snapshot.grants}
        empty_approvals = (
            snapshot.error
            if not snapshot.available
            else ("Approvals could not be read." if snapshot.error else _EMPTY_APPROVALS)
        )
        empty_grants = (
            snapshot.error
            if not snapshot.available
            else ("Grants could not be read." if snapshot.error else _EMPTY_GRANTS)
        )
        empty_audit = (
            snapshot.error
            if not snapshot.available
            else ("Audit records could not be read." if snapshot.error else _EMPTY_AUDIT)
        )
        self._fill(
            self._approvals_list,
            [row.display() for row in snapshot.approvals],
            empty_approvals,
            snapshot.approvals,
        )
        self._fill(
            self._grants_list,
            [row.display() for row in snapshot.grants],
            empty_grants,
            snapshot.grants,
        )
        self._fill(
            self._audit_list,
            [row.display() for row in snapshot.audit],
            empty_audit,
            snapshot.audit,
        )
        self._update_buttons()

    @staticmethod
    def _fill(widget: QListWidget, rows: list[str], empty_text: str, data: tuple[Any, ...]) -> None:
        widget.clear()
        if not rows:
            widget.addItem(QListWidgetItem(empty_text))
            return
        for text, row in zip(rows, data, strict=True):
            item = QListWidgetItem(text)
            identifier = (
                getattr(row, "approval_id", None)
                or getattr(row, "grant_id", None)
                or getattr(row, "audit_id", "")
            )
            item.setData(Qt.ItemDataRole.UserRole, identifier)
            widget.addItem(item)

    def _action_button(self, text: str, object_name: str, layout: QHBoxLayout) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        button.setEnabled(False)
        layout.addWidget(button, 0)
        return button

    def _on_approval_selected(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        self._selected_approval = (
            str(current.data(Qt.ItemDataRole.UserRole)) if current is not None else ""
        )
        self._update_buttons()

    def _on_grant_selected(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        self._selected_grant = (
            str(current.data(Qt.ItemDataRole.UserRole)) if current is not None else ""
        )
        self._update_buttons()

    def _update_buttons(self) -> None:
        approval = self._approvals.get(self._selected_approval)
        grant = self._grants.get(self._selected_grant)
        self._approve_button.setEnabled(approval is not None and approval.can_approve)
        self._deny_button.setEnabled(approval is not None and approval.can_deny)
        self._revoke_button.setEnabled(approval is not None and approval.can_revoke)
        self._revoke_grant_button.setEnabled(grant is not None and grant.can_revoke)

    # -- actions -----------------------------------------------------------

    def _apply(self, message: str) -> None:
        self._message.setText(message)
        self.refresh()

    def _on_approve(self) -> None:
        if self._selected_approval:
            self._apply(self._vm.approve(self._selected_approval))

    def _on_deny(self) -> None:
        if self._selected_approval:
            self._apply(self._vm.deny(self._selected_approval))

    def _on_revoke_approval(self) -> None:
        if self._selected_approval:
            self._apply(self._vm.revoke_approval(self._selected_approval))

    def _on_revoke_grant(self) -> None:
        if self._selected_grant:
            self._apply(self._vm.revoke_grant(self._selected_grant))
