"""Qt-free view model for the Delegation page (Phase 12).

Delegation tasks and provider status are read from a duck-typed manager on Core
services. The page never submits work: it lists the tasks actually recorded by
the manager, labels a mock provider as MOCK and reports a missing or unhealthy
main-agent adapter as UNAVAILABLE. Handoff prompts and permission contexts are
never displayed; result values are bounded and sensitive keys are redacted.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from orion.delegation.models import DelegationPayload
from orion.ui.viewmodels.service_lookup import (
    DELEGATION_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)

__all__ = ["DelegationSnapshot", "DelegationTaskRow", "DelegationViewModel"]

_MAX_TEXT = 160
_MAX_ARTIFACTS = 3
_SENSITIVE = ("token", "secret", "password", "credential", "prompt", "objective", "auth", "api_key")
_MOCK = "MOCK"
_UNAVAILABLE = "UNAVAILABLE"
_OPERATIONAL = "OPERATIONAL"


def _text(value: Any, limit: int = _MAX_TEXT) -> str:
    """Bound a duck-typed value to one readable line."""
    if value is None:
        return ""
    try:
        raw = getattr(value, "value", value)
    except Exception:
        raw = value
    text = " ".join(str(raw).split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _call(obj: Any, name: str) -> Any:
    method = _attr(obj, name)
    if not callable(method):
        return None
    try:
        return method()
    except Exception as exc:
        return f"__error__:{_text(exc)}"


def _short(identifier: str) -> str:
    return identifier[:8] if identifier else "(unknown)"


def _summary(value: Any) -> str:
    """Summarise a result mapping without echoing prompts or secret-like keys."""
    if not isinstance(value, Mapping):
        return _text(value, 100)
    parts: list[str] = []
    for key, item in list(value.items())[:_MAX_ARTIFACTS]:
        name = _text(key, 32) or "?"
        if any(word in name.lower() for word in _SENSITIVE):
            parts.append(f"{name}=<redacted>")
        else:
            parts.append(f"{name}={_text(item, 60)}")
    return "; ".join(parts)


@dataclass(frozen=True, slots=True)
class DelegationTaskRow:
    """One authoritative delegation record, bounded for display."""

    task_id: str
    status: str
    parent_task_id: str
    provider_task_id: str
    artifacts: tuple[str, ...]
    detail: str

    def display(self) -> str:
        line = (
            f"{_short(self.task_id)}  status={self.status or 'unknown'}  "
            f"parent={_short(self.parent_task_id) if self.parent_task_id else '-'}  "
            f"provider_task={self.provider_task_id or '-'}"
        )
        if self.artifacts:
            line += f"\n  artifacts={', '.join(self.artifacts)}"
        if self.detail:
            line += f"\n  {self.detail}"
        return line


@dataclass(frozen=True, slots=True)
class DelegationSnapshot:
    """Task rows plus the provider's honest connection status."""

    status: str
    reason: str
    tasks: tuple[DelegationTaskRow, ...]


class DelegationViewModel:
    """Reads delegation records from a duck-typed manager, never invents them."""

    def __init__(self, services: Any = None) -> None:
        self._services = services
        self._manager = service_from_services(services, DELEGATION_SERVICE_NAMES)

    @classmethod
    def from_provider(cls, provider: Any) -> DelegationViewModel:
        return cls(services_from_provider(provider))

    @property
    def is_connected(self) -> bool:
        return self._manager is not None

    def snapshot(self) -> DelegationSnapshot:
        if not self.is_connected:
            if self._services is None:
                reason = "No Core services are connected. Delegation state is unavailable."
            else:
                reason = (
                    "Core services do not expose a delegation manager. "
                    "Delegation tasks are unavailable."
                )
            return DelegationSnapshot(_UNAVAILABLE, reason, ())

        provider = _attr(self._manager, "provider")
        if provider is None:
            return DelegationSnapshot(
                _UNAVAILABLE, "No delegation provider is configured. Tasks are unavailable.", ()
            )

        reasons: list[str] = []
        manager_health = _call(self._manager, "health")
        provider_health = _call(provider, "health")
        if isinstance(manager_health, str) and manager_health.startswith("__error__:"):
            reasons.append(f"Delegation health could not be read: {manager_health[10:]}")
        elif manager_health is False:
            reasons.append("Delegation manager health check reported unhealthy.")
        if isinstance(provider_health, str) and provider_health.startswith("__error__:"):
            reasons.append(f"Delegation provider health could not be read: {provider_health[10:]}")
        elif provider_health is False:
            reasons.append("Delegation provider health check reported unhealthy.")
        if provider_health is None:
            # The provider's own health is authoritative; a manager health
            # report alone cannot verify the external adapter.
            reasons.append("Delegation provider does not expose a health check.")

        available = _attr(provider, "is_available")
        unavailable_reason = _text(_attr(provider, "unavailable_reason"), 120)
        last_error = _text(_attr(provider, "last_error"), 120)
        if available is False or (unavailable_reason and available is not True):
            reasons.append(
                f"Delegation provider is unavailable: {unavailable_reason or last_error}."
            )

        tasks, read_error = self._read_tasks()
        if read_error:
            reasons.append(read_error)

        if reasons:
            return DelegationSnapshot(_UNAVAILABLE, " ".join(reasons), tasks)
        if bool(_attr(provider, "is_mock", False)):
            return DelegationSnapshot(
                _MOCK, "Delegation provider is labelled MOCK. Returned work is not verified.", tasks
            )
        return DelegationSnapshot(_OPERATIONAL, "", tasks)

    # -- lifecycle actions -------------------------------------------------

    def progress_task(self, task_id: str) -> str:
        return self._task_action("Refresh handoff", "progress", task_id)

    def cancel_task(self, task_id: str) -> str:
        return self._task_action("Cancel handoff", "cancel", task_id)

    def verify_task(self, task_id: str) -> str:
        return self._task_action("Verify result", "verify_result", task_id)

    def submit_handoff(self, objective: str, workspace: str = "", approval_id: str = "") -> str:
        """Submit a handoff; on a permission denial, request the matching approval."""
        if not self.is_connected:
            return "Submit handoff failed: the delegation manager is not connected."
        text = objective.strip()
        if not text:
            return "Submit handoff failed: an objective is required."
        payload = DelegationPayload(
            objective=text[:2_000], allowed_workspace=workspace.strip()[:1024]
        )
        submit = getattr(self._manager, "submit", None)
        if not callable(submit):
            return "Submit handoff failed: the delegation manager cannot submit work."
        try:
            task = submit(payload, approval_id=approval_id) if approval_id else submit(payload)
        except Exception as exc:  # noqa: BLE001 - surfaced to the user
            message = f"Submit handoff failed: {type(exc).__name__}: {exc}"
            if getattr(exc, "error_code", "") == "delegation_permission_denied":
                approval = self._request_approval(payload)
                if approval:
                    message += (
                        f" Approval requested: {approval}. Approve it on the Approvals page, "
                        "then submit again with that approval id."
                    )
            return message
        return (
            f"Handoff submitted: {_text(_attr(task, 'task_id'))[:8]} "
            f"status={_text(_attr(task, 'status'))}."
        )

    def _request_approval(self, payload: DelegationPayload) -> str:
        provider = _attr(self._manager, "provider")
        requester = _attr(provider, "request_approval")
        if not callable(requester):
            return ""
        try:
            approval = requester(payload)
        except Exception:  # noqa: BLE001 - best effort; the denial is already reported
            return ""
        return _text(_attr(approval, "approval_id"))

    def _task_action(self, label: str, method: str, task_id: str) -> str:
        if not self.is_connected:
            return f"{label} failed: the delegation manager is not connected."
        call = getattr(self._manager, method, None)
        if not callable(call):
            return f"{label} failed: the delegation manager does not support {method}."
        try:
            result = call(task_id)
        except KeyError as exc:
            return f"{label} failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - reported to the user, never hidden
            return f"{label} failed: {type(exc).__name__}: {exc}"
        if method == "verify_result":
            return "Verification passed." if result else "Verification did not pass."
        status = _text(_attr(result, "status"))
        return f"{label} succeeded" + (f": status={status}." if status else ".")

    # -- internals ---------------------------------------------------------

    def _read_tasks(self) -> tuple[tuple[DelegationTaskRow, ...], str]:
        try:
            records = self._manager.list_tasks()
        except Exception as exc:
            return (), f"Delegation tasks could not be read: {_text(exc)}"
        if records is None:
            return (), ""
        try:
            rows = tuple(self._task_row(item) for item in records)
        except (TypeError, ValueError) as exc:
            return (), f"Delegation task records could not be read: {_text(exc)}"
        return rows, ""

    @staticmethod
    def _task_row(item: Any) -> DelegationTaskRow:
        error = _text(_attr(item, "error"), 120)
        result = _summary(_attr(item, "result"))
        detail = f"error={error}" if error else (f"result={result}" if result else "")
        raw_artifacts = _attr(item, "artifacts", ())
        if isinstance(raw_artifacts, (str, bytes)):
            raw_artifacts = (raw_artifacts,)
        try:
            artifacts = tuple(_text(part, 60) for part in list(raw_artifacts)[:_MAX_ARTIFACTS])
        except TypeError:
            artifacts = (_text(raw_artifacts, 60),)
        return DelegationTaskRow(
            task_id=_text(_attr(item, "task_id")),
            status=_text(_attr(item, "status")),
            parent_task_id=_text(_attr(item, "parent_task_id")),
            provider_task_id=_text(_attr(item, "provider_task_id"), 60),
            artifacts=artifacts,
            detail=detail,
        )
