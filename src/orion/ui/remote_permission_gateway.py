"""Remote Permission Gateway adapter for the Workstation client.

The Approvals page talks to a duck-typed gateway. In embedded mode that is the
real in-process gateway; in remote mode this adapter forwards the same
operations over the authenticated loopback Core API and rehydrates the typed
domain records the page renders.

It never invents a decision: every row comes from Core, and a failed request is
raised to the view model, which shows it as a failure.
"""

from __future__ import annotations

from typing import Any

from orion.permissions.models import ApprovalRequest, AuditRecord, PermissionGrant

__all__ = ["RemotePermissionGateway"]


class RemotePermissionGateway:
    """Gateway-shaped client over :class:`orion.core.client.CoreApiClient`."""

    is_mock = False

    def __init__(self, client: Any) -> None:
        self._client = client

    # -- state -------------------------------------------------------------

    def _state(self) -> dict[str, Any]:
        try:
            return self._client.permissions_state()
        except Exception:  # noqa: BLE001 - the page reports unavailable separately
            return {}

    @property
    def mode(self) -> str:
        return str(self._state().get("mode", "") or "")

    @property
    def paused(self) -> bool:
        return bool(self._state().get("paused", False))

    # -- reads -------------------------------------------------------------

    def list_approvals(self) -> list[ApprovalRequest]:
        return [ApprovalRequest.from_dict(row) for row in self._client.list_approvals()]

    def list_grants(self) -> list[PermissionGrant]:
        return [PermissionGrant.from_dict(row) for row in self._client.list_grants()]

    def audit_trail(self) -> list[AuditRecord]:
        return [AuditRecord.from_dict(row) for row in self._client.audit_records(limit=200)]

    # -- actions -----------------------------------------------------------

    def approve(self, approval_id: str) -> ApprovalRequest:
        return ApprovalRequest.from_dict(self._client.approve_permission(approval_id))

    def deny(self, approval_id: str) -> ApprovalRequest:
        return ApprovalRequest.from_dict(self._client.deny_permission(approval_id))

    def revoke_approval(self, approval_id: str) -> bool:
        return self._client.revoke_approval(approval_id)

    def revoke_grant(self, grant_id: str) -> bool:
        return self._client.revoke_grant(grant_id)
