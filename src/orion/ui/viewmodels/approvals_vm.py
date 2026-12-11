"""Qt-free view model for the Approvals page.

Every row comes from the real Permission Gateway exposed by Core. When the
gateway is absent the view model reports an honest unavailable state; it never
invents approvals or pretends an action succeeded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orion.ui.viewmodels.service_lookup import gateway_from_provider

__all__ = ["ApprovalRow", "ApprovalsSnapshot", "ApprovalsViewModel", "AuditRow", "GrantRow"]

_PENDING = "pending"
_APPROVED = "approved"
_MAX_AUDIT_ROWS = 50


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _short(identifier: str) -> str:
    return identifier[:8] if identifier else "(unknown)"


@dataclass(frozen=True, slots=True)
class ApprovalRow:
    """A single authoritative approval request."""

    approval_id: str
    capability_id: str
    action: str
    resource: str
    status: str
    scope: str
    risk: str
    expires_at: str | None
    approver: str | None
    decided_at: str | None
    expired: bool

    @property
    def can_approve(self) -> bool:
        return self.status == _PENDING and not self.expired

    @property
    def can_deny(self) -> bool:
        return self.can_approve

    @property
    def can_revoke(self) -> bool:
        return self.status in {_PENDING, _APPROVED}

    def display(self) -> str:
        suffix = " (expired)" if self.expired else ""
        lines = [
            f"{_short(self.approval_id)}  status={self.status}{suffix}",
            f"  capability={self.capability_id or '(unknown)'}  action={self.action or '-'}"
            f"  risk={self.risk or '-'}",
            f"  resource={self.resource or '-'}  scope={self.scope or '-'}",
        ]
        if self.approver:
            lines.append(f"  approver={self.approver}  decided_at={self.decided_at or '-'}")
        if self.expires_at:
            lines.append(f"  expires_at={self.expires_at}")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class GrantRow:
    """A single authoritative permission grant."""

    grant_id: str
    capability_id: str
    action: str
    resource: str
    scope: str
    persistent: bool
    revoked: bool
    active: bool
    expires_at: str | None

    @property
    def can_revoke(self) -> bool:
        return self.active and not self.revoked

    def display(self) -> str:
        state = "revoked" if self.revoked else ("active" if self.active else "inactive")
        return (
            f"{_short(self.grant_id)}  state={state}\n"
            f"  capability={self.capability_id or '(unknown)'}  action={self.action or '-'}"
            f"  scope={self.scope or '-'}\n"
            f"  resource={self.resource or '-'}  persistent={self.persistent}"
        )


@dataclass(frozen=True, slots=True)
class AuditRow:
    """A single Permission Gateway audit record."""

    audit_id: str
    timestamp: str
    actor: str
    capability_id: str
    action: str
    resource: str
    decision: str
    rationale_code: str
    outcome: str

    def display(self) -> str:
        stamp = self.timestamp[11:19] if len(self.timestamp) >= 19 else self.timestamp
        return (
            f"{stamp}  decision={self.decision or '-'}  outcome={self.outcome or '-'}\n"
            f"  capability={self.capability_id or '(unknown)'}  action={self.action or '-'}\n"
            f"  resource={self.resource or '-'}  rationale={self.rationale_code or '-'}"
        )


@dataclass(frozen=True, slots=True)
class ApprovalsSnapshot:
    """What the page may render; ``error`` is surfaced verbatim, never hidden."""

    available: bool
    mode: str
    paused: bool
    approvals: tuple[ApprovalRow, ...]
    grants: tuple[GrantRow, ...]
    audit: tuple[AuditRow, ...]
    audit_count: int
    error: str


class ApprovalsViewModel:
    """Reads approvals, grants and audit from a duck-typed Permission Gateway."""

    def __init__(self, gateway: Any = None) -> None:
        self._gateway = gateway

    @classmethod
    def from_provider(cls, provider: Any) -> ApprovalsViewModel:
        return cls(gateway_from_provider(provider))

    @property
    def is_connected(self) -> bool:
        gateway = self._gateway
        return bool(
            gateway is not None
            and callable(getattr(gateway, "list_approvals", None))
            and callable(getattr(gateway, "list_grants", None))
        )

    def snapshot(self) -> ApprovalsSnapshot:
        if not self.is_connected:
            return ApprovalsSnapshot(
                available=False,
                mode="",
                paused=False,
                approvals=(),
                grants=(),
                audit=(),
                audit_count=0,
                error=("Permission Gateway is not connected. No approvals or grants are shown."),
            )
        try:
            approvals = tuple(self._approval_row(item) for item in self._gateway.list_approvals())
            grants = tuple(self._grant_row(item) for item in self._gateway.list_grants())
            audit_reader = getattr(self._gateway, "audit_trail", None)
            records = tuple(audit_reader()) if callable(audit_reader) else ()
            audit = tuple(self._audit_row(item) for item in reversed(records[-_MAX_AUDIT_ROWS:]))
        except Exception as exc:
            # A failed read is shown as a failure, never as an empty healthy state.
            return ApprovalsSnapshot(
                available=True,
                mode="",
                paused=False,
                approvals=(),
                grants=(),
                audit=(),
                audit_count=0,
                error=f"Permission state could not be read: {exc}",
            )
        return ApprovalsSnapshot(
            available=True,
            mode=_text(getattr(self._gateway, "mode", "")),
            paused=bool(getattr(self._gateway, "paused", False)),
            approvals=approvals,
            grants=grants,
            audit=audit,
            audit_count=len(records),
            error="",
        )

    def approve(self, approval_id: str) -> str:
        return self._action(
            "Approved", "approve", approval_id, lambda: self._gateway.approve(approval_id)
        )

    def deny(self, approval_id: str) -> str:
        return self._action("Denied", "deny", approval_id, lambda: self._gateway.deny(approval_id))

    def revoke_approval(self, approval_id: str) -> str:
        if not self.is_connected:
            return self._no_gateway("revoke", approval_id)
        try:
            changed = self._gateway.revoke_approval(approval_id)
        except Exception as exc:
            return self._failed("revoke", approval_id, exc)
        if changed is False:
            return f"Approval {_short(approval_id)} was not found; nothing was revoked."
        return f"Revoked approval {_short(approval_id)}."

    def revoke_grant(self, grant_id: str) -> str:
        if not self.is_connected:
            return self._no_gateway("revoke", grant_id)
        try:
            changed = self._gateway.revoke_grant(grant_id)
        except Exception as exc:
            return self._failed("revoke", grant_id, exc)
        if changed is False:
            return f"Grant {_short(grant_id)} was not found; nothing was revoked."
        return f"Revoked grant {_short(grant_id)}."

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _approval_row(item: Any) -> ApprovalRow:
        expires_at = getattr(item, "expires_at", None)
        is_expired = getattr(item, "is_expired", None)
        return ApprovalRow(
            approval_id=str(getattr(item, "approval_id", "")),
            capability_id=str(getattr(item, "capability_id", "")),
            action=str(getattr(item, "action", "")),
            resource=str(getattr(item, "resource", "")),
            status=_text(getattr(item, "status", "")),
            scope=str(getattr(item, "scope", "")),
            risk=str(getattr(item, "risk", "")),
            expires_at=str(expires_at) if expires_at is not None else None,
            approver=getattr(item, "approver", None),
            decided_at=getattr(item, "decided_at", None),
            expired=bool(is_expired()) if callable(is_expired) else False,
        )

    @staticmethod
    def _grant_row(item: Any) -> GrantRow:
        expires_at = getattr(item, "expires_at", None)
        is_active = getattr(item, "is_active", None)
        return GrantRow(
            grant_id=str(getattr(item, "grant_id", "")),
            capability_id=str(getattr(item, "capability_id", "")),
            action=str(getattr(item, "action", "")),
            resource=str(getattr(item, "resource", "")),
            scope=str(getattr(item, "scope", "")),
            persistent=bool(getattr(item, "persistent", False)),
            revoked=bool(getattr(item, "revoked", False)),
            active=bool(is_active())
            if callable(is_active)
            else not bool(getattr(item, "revoked", False)),
            expires_at=str(expires_at) if expires_at is not None else None,
        )

    @staticmethod
    def _audit_row(item: Any) -> AuditRow:
        return AuditRow(
            audit_id=str(getattr(item, "audit_id", "")),
            timestamp=str(getattr(item, "timestamp", "")),
            actor=str(getattr(item, "actor", "")),
            capability_id=str(getattr(item, "capability_id", "")),
            action=str(getattr(item, "action", "")),
            resource=str(getattr(item, "resource", "")),
            decision=str(getattr(item, "decision", "")),
            rationale_code=str(getattr(item, "rationale_code", "")),
            outcome=str(getattr(item, "outcome", "")),
        )

    def _action(self, past: str, verb: str, target_id: str, call: Any) -> str:
        if not self.is_connected:
            return self._no_gateway(verb, target_id)
        try:
            call()
        except Exception as exc:
            return self._failed(verb, target_id, exc)
        return f"{past} {_short(target_id)}."

    @staticmethod
    def _no_gateway(verb: str, target_id: str) -> str:
        return f"Cannot {verb} {_short(target_id)}: Permission Gateway is not connected."

    @staticmethod
    def _failed(verb: str, target_id: str, exc: Exception) -> str:
        return f"Could not {verb} {_short(target_id)}: {exc}"
