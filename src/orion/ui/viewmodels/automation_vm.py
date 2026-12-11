"""Qt-free view model for the Automation page.

The automation service is optional in Core wiring. When it is not connected,
the view model says so explicitly. It never fabricates approved roots,
executables or execution records.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orion.ui.viewmodels.service_lookup import (
    AUTOMATION_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)

__all__ = ["AutomationApprovalRow", "AutomationSnapshot", "AutomationViewModel"]

_AUDIT_READERS = (
    "audit_records",
    "execution_audit",
    "list_executions",
    "audit_trail",
)


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _as_lines(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        return (str(value),)
    try:
        return tuple(str(item) for item in value)
    except TypeError:
        return (str(value),)


@dataclass(frozen=True, slots=True)
class AutomationApprovalRow:
    """A pending gateway decision that governs automation execution."""

    approval_id: str
    capability_id: str
    action: str
    resource: str
    status: str

    def display(self) -> str:
        return (
            f"{self.approval_id[:8]}  capability={self.capability_id}  "
            f"action={self.action or '-'}  status={self.status}\n"
            f"  resource={self.resource or '-'}"
        )


@dataclass(frozen=True, slots=True)
class AutomationSnapshot:
    """Authoritative allowlists and audit, or an explicit unavailable state."""

    available: bool
    reason: str
    approved_roots: tuple[str, ...]
    allowed_executables: tuple[str, ...]
    audit: tuple[str, ...]
    audit_status: str
    approvals: tuple[AutomationApprovalRow, ...] = ()


class AutomationViewModel:
    """Reads automation state from a duck-typed service on Core services."""

    def __init__(self, services: Any = None) -> None:
        self._services = services
        self._service = service_from_services(services, AUTOMATION_SERVICE_NAMES)

    @classmethod
    def from_provider(cls, provider: Any) -> AutomationViewModel:
        return cls(services_from_provider(provider))

    @property
    def is_connected(self) -> bool:
        return self._service is not None

    def snapshot(self) -> AutomationSnapshot:
        if not self.is_connected:
            if self._services is None:
                reason = "No Core services are connected. Automation state is unavailable."
            else:
                reason = (
                    "Core services do not expose an automation service. "
                    "Allowlists and execution audit are unavailable."
                )
            return AutomationSnapshot(
                available=False,
                reason=reason,
                approved_roots=(),
                allowed_executables=(),
                audit=(),
                audit_status="",
            )
        try:
            roots = self._read_allowlist("approved_roots", "list_approved_roots")
            executables = self._read_allowlist("allowed_executables", "list_allowed_executables")
            audit, audit_status = self._read_audit()
        except Exception as exc:
            return AutomationSnapshot(
                available=True,
                reason=f"Automation state could not be read: {exc}",
                approved_roots=(),
                allowed_executables=(),
                audit=(),
                audit_status="",
            )
        return AutomationSnapshot(
            available=True,
            reason="",
            approved_roots=tuple(sorted(roots)),
            allowed_executables=tuple(sorted(executables)),
            audit=audit,
            audit_status=audit_status,
            approvals=self._read_approvals(),
        )

    # -- approval decisions ------------------------------------------------

    def _gateway(self) -> Any:
        executor = getattr(self._service, "executor", None)
        return getattr(executor, "permission_gateway", None)

    def _read_approvals(self) -> tuple[AutomationApprovalRow, ...]:
        gateway = self._gateway()
        if gateway is None:
            return ()
        try:
            approvals = gateway.list_approvals()
        except Exception:  # noqa: BLE001 - the page shows unavailable rows instead
            return ()
        rows: list[AutomationApprovalRow] = []
        for item in approvals:
            capability = _text(getattr(item, "capability_id", ""))
            if capability != "automation.execute":
                continue
            rows.append(
                AutomationApprovalRow(
                    approval_id=_text(getattr(item, "approval_id", "")),
                    capability_id=capability,
                    action=_text(getattr(item, "action", "")),
                    resource=_text(getattr(item, "resource", "")),
                    status=_text(getattr(item, "status", "")),
                )
            )
        return tuple(rows)

    def approve(self, approval_id: str) -> str:
        return self._decision("Approve", "approve", approval_id)

    def deny(self, approval_id: str) -> str:
        return self._decision("Deny", "deny", approval_id)

    def _decision(self, label: str, method: str, approval_id: str) -> str:
        gateway = self._gateway()
        if gateway is None:
            return f"{label} failed: the permission gateway is not connected."
        call = getattr(gateway, method, None)
        if not callable(call):
            return f"{label} failed: the permission gateway does not support {method}."
        try:
            call(approval_id)
        except KeyError as exc:
            return f"{label} failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - reported, never hidden
            return f"{label} failed: {type(exc).__name__}: {exc}"
        return f"{label} succeeded for {approval_id[:8]}."

    # -- internals ---------------------------------------------------------

    def _read_allowlist(self, attribute: str, method: str) -> tuple[str, ...]:
        values = _as_lines(getattr(self._service, attribute, None))
        if not values:
            # AutomationService delegates the executable allowlist to its
            # hardened executor; both shapes are real, neither is simulated.
            executor = getattr(self._service, "executor", None)
            values = _as_lines(getattr(executor, attribute, None))
        if values:
            return values
        reader = getattr(self._service, method, None)
        return _as_lines(reader()) if callable(reader) else ()

    def _read_audit(self) -> tuple[tuple[str, ...], str]:
        for name in _AUDIT_READERS:
            reader = getattr(self._service, name, None)
            if callable(reader):
                records = reader()
                return tuple(self._format_record(record) for record in records), ""
        return (), "Execution audit is not exposed by the connected automation service."

    @staticmethod
    def _format_record(record: Any) -> str:
        fields = ("timestamp", "request_id", "executable", "exit_code", "decision", "outcome")
        parts = [f"{field}={_text(getattr(record, field, None))}" for field in fields]
        return "  ".join(part for part in parts if not part.endswith("="))
