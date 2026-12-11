"""Qt-free view model for the Workflows page.

Procedures and goals are read from an optional duck-typed workflow manager on
Core services. The page displays review state, permission scopes and budgets
exactly as recorded; an unwired manager is reported as unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orion.ui.viewmodels.service_lookup import (
    WORKFLOW_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)

__all__ = ["GoalRow", "ProcedureRow", "WorkflowsSnapshot", "WorkflowsViewModel"]


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _items(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        return (str(value),)
    try:
        return tuple(str(item) for item in value)
    except TypeError:
        return (str(value),)


@dataclass(frozen=True, slots=True)
class ProcedureRow:
    procedure_id: str
    name: str
    version: str
    purpose: str
    review_state: str
    enabled: bool
    permissions: tuple[str, ...]
    capability_ids: tuple[str, ...]

    def display(self) -> str:
        return (
            f"{self.name or self.procedure_id[:8]}  v{self.version or '?'}  "
            f"review={self.review_state or 'unknown'}  enabled={self.enabled}\n"
            f"  permissions={', '.join(self.permissions) or 'none'}"
            f"  capabilities={', '.join(self.capability_ids) or 'none'}"
            + (f"\n  purpose={self.purpose}" if self.purpose else "")
        )


@dataclass(frozen=True, slots=True)
class GoalRow:
    goal_id: str
    name: str
    scope: str
    review_state: str
    enabled: bool
    trigger: str
    permissions: tuple[str, ...]
    budget_calls: int
    budget_tokens: int
    budget_seconds: float
    stop_conditions: tuple[str, ...]

    def display(self) -> str:
        return (
            f"{self.name or self.goal_id[:8]}  review={self.review_state or 'unknown'}"
            f"  enabled={self.enabled}  trigger={self.trigger or 'manual'}\n"
            f"  scope={self.scope or '-'}  permissions={', '.join(self.permissions) or 'none'}\n"
            f"  budget: calls={self.budget_calls} tokens={self.budget_tokens}"
            f" seconds={self.budget_seconds}"
            + (f"\n  stop: {', '.join(self.stop_conditions)}" if self.stop_conditions else "")
        )


@dataclass(frozen=True, slots=True)
class WorkflowsSnapshot:
    available: bool
    reason: str
    procedures: tuple[ProcedureRow, ...]
    goals: tuple[GoalRow, ...]


class WorkflowsViewModel:
    """Reads procedures and goals from a duck-typed workflow manager."""

    def __init__(self, services: Any = None) -> None:
        self._services = services
        self._manager = service_from_services(services, WORKFLOW_SERVICE_NAMES)

    @classmethod
    def from_provider(cls, provider: Any) -> WorkflowsViewModel:
        return cls(services_from_provider(provider))

    @property
    def is_connected(self) -> bool:
        return self._manager is not None

    def snapshot(self) -> WorkflowsSnapshot:
        if not self.is_connected:
            if self._services is None:
                reason = "No Core services are connected. Workflow state is unavailable."
            else:
                reason = (
                    "Core services do not expose a workflow manager. "
                    "Procedures and goals are unavailable."
                )
            return WorkflowsSnapshot(available=False, reason=reason, procedures=(), goals=())
        try:
            procedures = tuple(
                self._procedure_row(item) for item in self._manager.list_procedures()
            )
            goals = tuple(self._goal_row(item) for item in self._manager.list_goals())
        except Exception as exc:
            return WorkflowsSnapshot(
                available=True,
                reason=f"Workflow state could not be read: {exc}",
                procedures=(),
                goals=(),
            )
        return WorkflowsSnapshot(available=True, reason="", procedures=procedures, goals=goals)

    # -- review actions ----------------------------------------------------

    def approve_procedure(self, procedure_id: str) -> str:
        return self._action("Approve procedure", "approve_procedure", procedure_id)

    def reject_procedure(self, procedure_id: str) -> str:
        return self._action("Reject procedure", "reject_procedure", procedure_id)

    def revoke_procedure(self, procedure_id: str) -> str:
        return self._action("Revoke procedure", "revoke_procedure", procedure_id)

    def pause_goal(self, goal_id: str) -> str:
        return self._action("Pause goal", "pause_goal", goal_id)

    def resume_goal(self, goal_id: str) -> str:
        return self._action("Resume goal", "resume_goal", goal_id)

    def disable_goal(self, goal_id: str) -> str:
        return self._action("Disable goal", "disable_goal", goal_id)

    def _action(self, label: str, method: str, target_id: str) -> str:
        if not self.is_connected:
            return f"{label} failed: the workflow manager is not connected."
        call = getattr(self._manager, method, None)
        if not callable(call):
            return f"{label} failed: the workflow manager does not support {method}."
        try:
            call(target_id)
        except KeyError as exc:
            return f"{label} failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - reported to the user, never hidden
            return f"{label} failed: {type(exc).__name__}: {exc}"
        return f"{label} succeeded."

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _procedure_row(item: Any) -> ProcedureRow:
        return ProcedureRow(
            procedure_id=str(getattr(item, "procedure_id", "")),
            name=str(getattr(item, "name", "")),
            version=str(getattr(item, "version", "")),
            purpose=str(getattr(item, "purpose", "")),
            review_state=_text(getattr(item, "review_state", "")),
            enabled=bool(getattr(item, "enabled", False)),
            permissions=_items(getattr(item, "permissions", ())),
            capability_ids=_items(getattr(item, "capability_ids", ())),
        )

    @staticmethod
    def _goal_row(item: Any) -> GoalRow:
        return GoalRow(
            goal_id=str(getattr(item, "goal_id", "")),
            name=str(getattr(item, "name", "")),
            scope=str(getattr(item, "scope", "")),
            review_state=_text(getattr(item, "review_state", "")),
            enabled=bool(getattr(item, "enabled", False)),
            trigger=_text(getattr(item, "trigger_type", "")),
            permissions=_items(getattr(item, "permissions", ())),
            budget_calls=int(getattr(item, "budget_calls", 0)),
            budget_tokens=int(getattr(item, "budget_tokens", 0)),
            budget_seconds=float(getattr(item, "budget_seconds", 0.0)),
            stop_conditions=_items(getattr(item, "stop_conditions", ())),
        )
