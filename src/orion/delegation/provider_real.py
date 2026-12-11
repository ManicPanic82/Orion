"""Real main-agent delegation adapter boundary.

The external transport is injected; nothing about its protocol is assumed and
no third-party client is imported at module import time. External transfer is
authorised by Orion's PermissionGateway, the handoff payload is constructed
here (never copied from model-provided context), and returned work is treated
as an untrusted observation until an explicit verifier inspects it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from orion.delegation.models import DelegationPayload, DelegationStatus, DelegationTask
from orion.delegation.provider import DelegationProvider
from orion.permissions.gateway import PermissionGateway
from orion.permissions.models import PermissionDecision, PolicyDecision

__all__ = [
    "AvailabilityProbe",
    "DelegationHandoff",
    "DelegationPermissionError",
    "DelegationRealError",
    "DelegationTransportError",
    "DelegationUnavailableError",
    "RealDelegationProvider",
    "TransportFn",
    "VerifierFn",
]


class DelegationRealError(RuntimeError):
    """Typed base error for real delegation operations."""

    error_code = "delegation_real_error"

    def __init__(
        self,
        message: str,
        *,
        reason: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason or message
        self.details = dict(details or {})


class DelegationUnavailableError(DelegationRealError):
    """No usable transport or permission gateway is configured."""

    error_code = "delegation_unavailable"


class DelegationPermissionError(DelegationRealError):
    """The permission gateway did not authorise this external transfer."""

    error_code = "delegation_permission_denied"

    def __init__(
        self,
        message: str,
        *,
        rationale_code: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, reason=rationale_code, details=details)
        self.rationale_code = rationale_code


class DelegationTransportError(DelegationRealError):
    """The injected transport failed or returned an unusable response."""

    error_code = "delegation_transport_failed"


@dataclass(frozen=True, slots=True)
class DelegationHandoff:
    """Structured, permission-bound package sent to the external agent."""

    handoff_id: str = field(default_factory=lambda: str(uuid4()))
    parent_task_id: str | None = None
    contract_version: str = "1.0"
    payload: dict[str, Any] = field(default_factory=dict)
    permission_context: dict[str, Any] = field(default_factory=dict)
    submitted_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return {
            "handoff_id": self.handoff_id,
            "parent_task_id": self.parent_task_id,
            "contract_version": self.contract_version,
            "payload": dict(self.payload),
            "permission_context": dict(self.permission_context),
            "submitted_at": self.submitted_at,
        }


TransportFn = Callable[[dict[str, Any]], dict[str, Any]]
VerifierFn = Callable[[DelegationTask, dict[str, Any]], bool]
AvailabilityProbe = Callable[[], bool]

_STATUS_MAP: dict[str, DelegationStatus] = {
    "submitted": DelegationStatus.SUBMITTED,
    "running": DelegationStatus.RUNNING,
    "completed": DelegationStatus.COMPLETED,
    "failed": DelegationStatus.FAILED,
    "timed_out": DelegationStatus.TIMED_OUT,
    "timeout": DelegationStatus.TIMED_OUT,
    "cancelled": DelegationStatus.CANCELLED,
    "canceled": DelegationStatus.CANCELLED,
}


def _parse_status(value: Any) -> DelegationStatus:
    if isinstance(value, DelegationStatus):
        return value
    key = str(value or "").strip().lower()
    if key not in _STATUS_MAP:
        raise DelegationTransportError(f"unrecognised delegation status: {value!r}")
    return _STATUS_MAP[key]


class RealDelegationProvider(DelegationProvider):
    """Real delegation adapter implementing the existing provider contract."""

    def __init__(
        self,
        *,
        transport: TransportFn | None = None,
        gateway: PermissionGateway | None = None,
        availability_probe: AvailabilityProbe | None = None,
        verifier: VerifierFn | None = None,
        capability_id: str = "delegation.external_transfer",
    ) -> None:
        self._transport = transport
        self._gateway = gateway
        self._probe = availability_probe
        self._verifier = verifier
        self._capability_id = capability_id
        self._tasks: dict[str, DelegationTask] = {}
        self._handoffs: dict[str, DelegationHandoff] = {}
        self._verified: set[str] = set()
        self._lock = threading.RLock()
        self.is_mock = False
        self.last_error: str | None = None
        self._reason = ""
        self._available = self._evaluate_availability()

    # -- availability -----------------------------------------------------

    def _evaluate_availability(self) -> bool:
        if self._transport is None:
            self._reason = "no delegation transport callable is configured"
            return False
        if self._gateway is None:
            # Fail closed: every side effect needs a permission decision.
            self._reason = "permission gateway is unavailable"
            return False
        if self._probe is not None:
            try:
                ok = bool(self._probe())
            except Exception as exc:
                self._reason = f"delegation availability probe failed ({type(exc).__name__})"
                return False
            if not ok:
                self._reason = "delegation availability probe reported unavailable"
                return False
        return True

    @property
    def is_available(self) -> bool:
        return self._available

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    def health(self) -> bool:
        return self.is_available

    def _require_available(self, operation: str) -> None:
        if not self.is_available:
            raise DelegationUnavailableError(
                f"real delegation cannot {operation}: provider unavailable",
                reason=self.unavailable_reason,
                details={"operation": operation},
            )

    # -- permission inheritance ------------------------------------------

    def request_approval(
        self, payload: DelegationPayload, *, parent_task_id: str | None = None
    ) -> Any:
        """Create the gateway approval that a later submit can consume.

        The binding mirrors :meth:`_authorise` exactly: same capability,
        action, resource, scope, task id and argument hash.
        """
        if self._gateway is None:
            raise DelegationUnavailableError(
                "delegation approval unavailable: permission gateway is not configured"
            )
        return self._gateway.request_approval(
            capability_id=self._capability_id,
            action="submit",
            resource=payload.allowed_workspace,
            scope=payload.scope,
            task_id=parent_task_id,
            args=payload.as_dict(),
        )

    def _authorise(
        self,
        payload: DelegationPayload,
        *,
        parent_task_id: str | None,
        approval_id: str | None,
        action: str,
    ) -> PolicyDecision:
        if self._gateway is None:
            raise DelegationUnavailableError(
                "delegation blocked: permission gateway is unavailable",
                reason="fail closed",
            )
        decision = self._gateway.decide(
            self._capability_id,
            payload.allowed_workspace,
            action=action,
            scope=payload.scope,
            task_id=parent_task_id,
            args=payload.as_dict(),
            approval_id=approval_id,
            idempotency="non_idempotent",
        )
        if decision.decision is PermissionDecision.ALLOW:
            return decision
        if decision.decision is PermissionDecision.REQUIRE_APPROVAL:
            raise DelegationPermissionError(
                "delegation requires user approval before external transfer",
                rationale_code=decision.rationale_code,
                details=decision.as_dict(),
            )
        raise DelegationPermissionError(
            "permission gateway denied the external transfer",
            rationale_code=decision.rationale_code,
            details=decision.as_dict(),
        )

    def _build_handoff(
        self,
        payload: DelegationPayload,
        *,
        parent_task_id: str | None,
        decision: PolicyDecision,
    ) -> DelegationHandoff:
        """Build a payload from known fields only.

        ``DelegationPayload.permission_context`` is caller-supplied and is
        deliberately *not* forwarded: the external agent inherits Orion's
        decision rather than declaring its own permissions.
        """
        safe_payload = {
            "objective": payload.objective,
            "scope": payload.scope,
            "constraints": list(payload.constraints),
            "allowed_workspace": payload.allowed_workspace,
            "expected_artifacts": list(payload.expected_artifacts),
            "acceptance_criteria": list(payload.acceptance_criteria),
        }
        permission_context = {
            "inherited": True,
            "capability_id": self._capability_id,
            "decision": decision.decision.value,
            "rationale_code": decision.rationale_code,
            "grant_id": decision.grant_id,
            "approval_id": decision.approval_id,
            "allowed_workspace": payload.allowed_workspace,
        }
        return DelegationHandoff(
            parent_task_id=parent_task_id,
            payload=safe_payload,
            permission_context=permission_context,
        )

    # -- transport --------------------------------------------------------

    def _call_transport(self, request: dict[str, Any], operation: str) -> dict[str, Any]:
        try:
            response = self._transport(request)  # type: ignore[misc]
        except DelegationRealError:
            raise
        except Exception as exc:
            self.last_error = f"delegation transport failed ({type(exc).__name__})"
            raise DelegationTransportError(
                f"delegation {operation} transport failed ({type(exc).__name__})"
            ) from exc
        if not isinstance(response, Mapping):
            raise DelegationTransportError("delegation transport returned a non-mapping response")
        return dict(response)

    def _apply_response(self, task: DelegationTask, response: dict[str, Any]) -> None:
        if "status" in response and response["status"] not in (None, ""):
            task.status = _parse_status(response["status"])
        if "result" in response:
            result = response["result"]
            if not isinstance(result, Mapping):
                raise DelegationTransportError("delegation result must be a mapping")
            task.result = dict(result)
        if "artifacts" in response:
            artifacts = response["artifacts"]
            if not isinstance(artifacts, (list, tuple)) or not all(
                isinstance(item, str) for item in artifacts
            ):
                raise DelegationTransportError("delegation artifacts must be a list of strings")
            task.artifacts = list(artifacts)
        if "error" in response:
            task.error = None if response["error"] is None else str(response["error"])
        task.updated_at = datetime.now(UTC).isoformat()

    # -- contract ---------------------------------------------------------

    def submit(
        self,
        payload: DelegationPayload,
        *,
        parent_task_id: str | None = None,
        approval_id: str | None = None,
    ) -> DelegationTask:
        self._require_available("submit")
        decision = self._authorise(
            payload,
            parent_task_id=parent_task_id,
            approval_id=approval_id,
            action="submit",
        )
        handoff = self._build_handoff(payload, parent_task_id=parent_task_id, decision=decision)
        response = self._call_transport(handoff.as_dict(), "submit")
        provider_task_id = str(response.get("provider_task_id") or "")
        if not provider_task_id:
            raise DelegationTransportError("delegation response has no provider task id")
        task = DelegationTask(
            parent_task_id=parent_task_id,
            payload=payload,
            provider_task_id=provider_task_id,
            status=DelegationStatus.SUBMITTED,
        )
        self._apply_response(task, response)
        with self._lock:
            self._tasks[task.task_id] = task
            self._handoffs[task.task_id] = handoff
            self._verified.discard(task.task_id)
        return task

    def progress(self, task_id: str) -> DelegationTask:
        self._require_available("progress")
        task = self._get_task(task_id)
        request = {
            "op": "progress",
            "task_id": task.provider_task_id,
            "handoff_id": self._handoffs[task_id].handoff_id,
        }
        response = self._call_transport(request, "progress")
        self._apply_response(task, response)
        if task.status is not DelegationStatus.COMPLETED:
            with self._lock:
                self._verified.discard(task_id)
        return task

    def cancel(self, task_id: str) -> DelegationTask:
        self._require_available("cancel")
        task = self._get_task(task_id)
        self._authorise(
            task.payload,
            parent_task_id=task.parent_task_id,
            approval_id=None,
            action="cancel",
        )
        response = self._call_transport(
            {
                "op": "cancel",
                "task_id": task.provider_task_id,
                "handoff_id": self._handoffs[task_id].handoff_id,
            },
            "cancel",
        )
        self._apply_response(task, response)
        with self._lock:
            self._verified.discard(task_id)
        return task

    # -- verification -----------------------------------------------------

    def _get_task(self, task_id: str) -> DelegationTask:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            raise DelegationRealError(f"delegation not found: {task_id}")
        return task

    def verify(self, task_id: str, *, verifier: VerifierFn | None = None) -> bool:
        """Inspect returned work; never accept a provider's COMPLETED on trust."""
        task = self._get_task(task_id)
        check = verifier if verifier is not None else self._verifier
        if task.status is not DelegationStatus.COMPLETED:
            with self._lock:
                self._verified.discard(task_id)
            return False
        if check is None:
            self.last_error = "no delegation result verifier is configured"
            with self._lock:
                self._verified.discard(task_id)
            return False
        try:
            accepted = bool(check(task, dict(task.result)))
        except Exception as exc:
            self.last_error = f"delegation verification failed ({type(exc).__name__})"
            accepted = False
        with self._lock:
            if accepted:
                self._verified.add(task_id)
            else:
                self._verified.discard(task_id)
        return accepted

    def is_verified(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._verified

    def handoff_for(self, task_id: str) -> dict[str, Any]:
        """Return the evidence package actually sent to the external agent."""
        self._get_task(task_id)
        with self._lock:
            return self._handoffs[task_id].as_dict()
