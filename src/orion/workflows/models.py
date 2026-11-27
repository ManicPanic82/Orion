"""Workflow/procedure models for Orion capability expansion."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class ReviewState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVOKED = "revoked"


class TriggerType(StrEnum):
    DAILY = "daily"
    SCHEDULED = "scheduled"
    MANUAL = "manual"
    QUIET_HOURS = "quiet_hours"


class WorkflowBlockReason(StrEnum):
    """Explicit, inspectable reasons why an automated action did not run."""

    NO_GATEWAY = "no_gateway"
    NO_PERMISSIONS = "no_permissions_declared"
    GATEWAY_DENIED = "gateway_denied"
    NOT_APPROVED = "not_approved"
    DISABLED = "disabled"
    STOPPED = "stopped"
    QUIET_HOURS = "quiet_hours"
    NOT_DUE = "not_due"
    CAPABILITY_UNAVAILABLE = "capability_unavailable"
    UNKNOWN_PROCEDURE = "unknown_procedure"
    BUDGET_EXCEEDED = "budget_exceeded"


class WorkflowDenied(PermissionError):
    """A procedure, goal, or trigger was not authorised to take an action."""

    def __init__(
        self,
        reason: WorkflowBlockReason | str,
        details: str = "",
        *,
        capability_id: str = "",
    ) -> None:
        self.reason = WorkflowBlockReason(reason)
        self.details = details
        self.capability_id = capability_id
        message = self.reason.value if not details else f"{self.reason.value}: {details}"
        super().__init__(message)


class WorkflowBudgetExceeded(RuntimeError):
    """A declared budget would be exceeded by the requested action."""

    def __init__(self, kind: str, used: float, limit: float) -> None:
        self.kind = kind
        self.used = used
        self.limit = limit
        super().__init__(f"budget exceeded ({kind}): {used} >= {limit}")


@dataclass(slots=True)
class Budget:
    """Bounded resource counts for a goal or trigger."""

    max_calls: int = 10
    max_tokens: int = 100_000
    max_seconds: float = 3600.0
    used_calls: int = 0
    used_tokens: int = 0
    used_seconds: float = 0.0

    def sync_limits(self, *, calls: int, tokens: int, seconds: float) -> None:
        self.max_calls, self.max_tokens, self.max_seconds = calls, tokens, seconds

    def exceeded_by(self, *, calls: int = 1, tokens: int = 0, seconds: float = 0.0) -> str | None:
        if calls < 0 or tokens < 0 or seconds < 0:
            raise ValueError("budget consumption cannot be negative")
        if self.used_calls + calls > self.max_calls:
            return "calls"
        if self.used_tokens + tokens > self.max_tokens:
            return "tokens"
        if self.used_seconds + seconds > self.max_seconds:
            return "seconds"
        return None

    def consume(self, *, calls: int = 1, tokens: int = 0, seconds: float = 0.0) -> None:
        kind = self.exceeded_by(calls=calls, tokens=tokens, seconds=seconds)
        if kind is not None:
            used = {
                "calls": self.used_calls,
                "tokens": self.used_tokens,
                "seconds": self.used_seconds,
            }
            limit = {
                "calls": self.max_calls,
                "tokens": self.max_tokens,
                "seconds": self.max_seconds,
            }
            raise WorkflowBudgetExceeded(kind, used[kind], limit[kind])
        self.used_calls += calls
        self.used_tokens += tokens
        self.used_seconds += seconds

    @property
    def exhausted(self) -> bool:
        return (
            self.used_calls >= self.max_calls
            or self.used_tokens >= self.max_tokens
            or self.used_seconds >= self.max_seconds
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_calls": self.max_calls,
            "max_tokens": self.max_tokens,
            "max_seconds": self.max_seconds,
            "used_calls": self.used_calls,
            "used_tokens": self.used_tokens,
            "used_seconds": self.used_seconds,
            "exhausted": self.exhausted,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Budget:
        """Rebuild a budget from a persisted record, validating every field."""
        return cls(
            max_calls=int(raw["max_calls"]),
            max_tokens=int(raw["max_tokens"]),
            max_seconds=float(raw["max_seconds"]),
            used_calls=int(raw.get("used_calls", 0)),
            used_tokens=int(raw.get("used_tokens", 0)),
            used_seconds=float(raw.get("used_seconds", 0.0)),
        )


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@dataclass(slots=True)
class QuietHours:
    """A UTC hour window; critical notifications are never suppressed."""

    start_hour: int = 22
    end_hour: int = 7

    def __post_init__(self) -> None:
        if not 0 <= self.start_hour <= 23 or not 0 <= self.end_hour <= 23:
            raise ValueError("quiet hours must be hours between 0 and 23")

    def contains(self, now: datetime | None = None) -> bool:
        hour = (now or datetime.now(UTC)).hour
        if self.start_hour <= self.end_hour:
            return self.start_hour <= hour < self.end_hour
        return hour >= self.start_hour or hour < self.end_hour

    def as_dict(self) -> dict[str, Any]:
        return {"start_hour": self.start_hour, "end_hour": self.end_hour}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuietHours:
        return cls(start_hour=int(raw["start_hour"]), end_hour=int(raw["end_hour"]))


@dataclass(slots=True)
class Schedule:
    """Deterministic due-time predicate for a trigger (no background thread)."""

    trigger_type: TriggerType = TriggerType.MANUAL
    interval_seconds: float | None = None
    at_hour: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.trigger_type, str):
            self.trigger_type = TriggerType(self.trigger_type)
        if self.at_hour is not None and not 0 <= self.at_hour <= 23:
            raise ValueError("at_hour must be between 0 and 23")
        if self.interval_seconds is not None and self.interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")

    def is_due(self, now: datetime | None = None, last_fired_at: str | None = None) -> bool:
        current = now or datetime.now(UTC)
        if self.trigger_type is TriggerType.MANUAL:
            return True
        if self.trigger_type is TriggerType.QUIET_HOURS:
            return QuietHours().contains(current)
        if self.trigger_type is TriggerType.DAILY:
            if self.at_hour is None or current.hour != self.at_hour:
                return False
            previous = _parse_iso(last_fired_at)
            return previous is None or previous.date() != current.date()
        if self.interval_seconds is None:
            return False
        previous = _parse_iso(last_fired_at)
        if previous is None:
            return True
        return (current - previous).total_seconds() >= self.interval_seconds

    def as_dict(self) -> dict[str, Any]:
        return {
            "trigger_type": self.trigger_type.value,
            "interval_seconds": self.interval_seconds,
            "at_hour": self.at_hour,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Schedule:
        return cls(
            trigger_type=TriggerType(raw["trigger_type"]),
            interval_seconds=raw.get("interval_seconds"),
            at_hour=raw.get("at_hour"),
        )


@dataclass(slots=True)
class Procedure:
    procedure_id: str = field(default_factory=lambda: str(uuid4()))
    version: str = "1"
    name: str = ""
    purpose: str = ""
    preconditions: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    permissions: list[str] = field(default_factory=list)
    capability_ids: list[str] = field(default_factory=list)
    review_state: ReviewState = ReviewState.PENDING
    enabled: bool = False
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return {
            "procedure_id": self.procedure_id,
            "version": self.version,
            "name": self.name,
            "purpose": self.purpose,
            "preconditions": list(self.preconditions),
            "steps": list(self.steps),
            "inputs": dict(self.inputs),
            "outputs": dict(self.outputs),
            "permissions": list(self.permissions),
            "capability_ids": list(self.capability_ids),
            "review_state": self.review_state.value,
            "enabled": self.enabled,
            "created_at": self.created_at,
        }

    def validate(self) -> list[str]:
        problems = []
        if not self.name:
            problems.append("name required")
        if not self.steps:
            problems.append("steps required")
        return problems

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Procedure:
        return cls(
            procedure_id=str(raw["procedure_id"]),
            version=str(raw.get("version", "1")),
            name=str(raw.get("name", "")),
            purpose=str(raw.get("purpose", "")),
            preconditions=list(raw.get("preconditions") or []),
            steps=list(raw.get("steps") or []),
            inputs=dict(raw.get("inputs") or {}),
            outputs=dict(raw.get("outputs") or {}),
            permissions=list(raw.get("permissions") or []),
            capability_ids=list(raw.get("capability_ids") or []),
            review_state=ReviewState(raw.get("review_state", ReviewState.PENDING.value)),
            enabled=bool(raw.get("enabled", False)),
            created_at=str(raw.get("created_at") or datetime.now(UTC).isoformat()),
        )


@dataclass(slots=True)
class Goal:
    goal_id: str = field(default_factory=lambda: str(uuid4()))
    name: str = ""
    success_criteria: list[str] = field(default_factory=list)
    scope: str = ""
    budget_calls: int = 100
    budget_tokens: int = 100000
    budget_seconds: float = 3600.0
    stop_conditions: list[str] = field(default_factory=list)
    schedule: dict[str, Any] = field(default_factory=dict)
    trigger_type: TriggerType = TriggerType.MANUAL
    enabled: bool = True
    stopped: bool = False
    last_run_at: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    permissions: list[str] = field(default_factory=list)
    procedure_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "name": self.name,
            "success_criteria": list(self.success_criteria),
            "scope": self.scope,
            "budget_calls": self.budget_calls,
            "budget_tokens": self.budget_tokens,
            "budget_seconds": self.budget_seconds,
            "stop_conditions": list(self.stop_conditions),
            "schedule": dict(self.schedule),
            "trigger_type": self.trigger_type.value,
            "enabled": self.enabled,
            "stopped": self.stopped,
            "last_run_at": self.last_run_at,
            "created_at": self.created_at,
            "permissions": list(self.permissions),
            "procedure_ids": list(self.procedure_ids),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Goal:
        return cls(
            goal_id=str(raw["goal_id"]),
            name=str(raw.get("name", "")),
            success_criteria=list(raw.get("success_criteria") or []),
            scope=str(raw.get("scope", "")),
            budget_calls=int(raw.get("budget_calls", 100)),
            budget_tokens=int(raw.get("budget_tokens", 100_000)),
            budget_seconds=float(raw.get("budget_seconds", 3600.0)),
            stop_conditions=list(raw.get("stop_conditions") or []),
            schedule=dict(raw.get("schedule") or {}),
            trigger_type=TriggerType(raw.get("trigger_type", TriggerType.MANUAL.value)),
            enabled=bool(raw.get("enabled", True)),
            stopped=bool(raw.get("stopped", False)),
            last_run_at=raw.get("last_run_at"),
            created_at=str(raw.get("created_at") or datetime.now(UTC).isoformat()),
            permissions=list(raw.get("permissions") or []),
            procedure_ids=list(raw.get("procedure_ids") or []),
        )


@dataclass(slots=True)
class Trigger:
    """A bounded, scoped schedule that can fire a saved procedure or goal."""

    trigger_id: str = field(default_factory=lambda: str(uuid4()))
    name: str = ""
    goal_id: str = ""
    procedure_id: str = ""
    schedule: Schedule = field(default_factory=Schedule)
    scope: str = ""
    priority: str = "normal"
    budget: Budget = field(default_factory=Budget)
    quiet_hours: QuietHours | None = None
    enabled: bool = True
    stopped: bool = False
    max_runs: int | None = None
    run_count: int = 0
    last_fired_at: str | None = None

    def validate(self) -> list[str]:
        problems = []
        if not self.scope:
            problems.append("scope required")
        if self.priority not in ("low", "normal", "critical"):
            problems.append("priority must be low, normal, or critical")
        if not self.goal_id and not self.procedure_id:
            problems.append("goal_id or procedure_id required")
        if self.max_runs is not None and self.max_runs < 1:
            problems.append("max_runs must be positive")
        return problems

    def as_dict(self) -> dict[str, Any]:
        return {
            "trigger_id": self.trigger_id,
            "name": self.name,
            "goal_id": self.goal_id,
            "procedure_id": self.procedure_id,
            "schedule": self.schedule.as_dict(),
            "scope": self.scope,
            "priority": self.priority,
            "budget": self.budget.as_dict(),
            "quiet_hours": None if self.quiet_hours is None else self.quiet_hours.as_dict(),
            "enabled": self.enabled,
            "stopped": self.stopped,
            "max_runs": self.max_runs,
            "run_count": self.run_count,
            "last_fired_at": self.last_fired_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Trigger:
        quiet = raw.get("quiet_hours")
        return cls(
            trigger_id=str(raw["trigger_id"]),
            name=str(raw.get("name", "")),
            goal_id=str(raw.get("goal_id", "")),
            procedure_id=str(raw.get("procedure_id", "")),
            schedule=Schedule.from_dict(raw["schedule"]),
            scope=str(raw.get("scope", "")),
            priority=str(raw.get("priority", "normal")),
            budget=Budget.from_dict(raw["budget"]),
            quiet_hours=None if quiet is None else QuietHours.from_dict(quiet),
            enabled=bool(raw.get("enabled", True)),
            stopped=bool(raw.get("stopped", False)),
            max_runs=raw.get("max_runs"),
            run_count=int(raw.get("run_count", 0)),
            last_fired_at=raw.get("last_fired_at"),
        )


@dataclass(slots=True)
class WorkflowAuthorization:
    """An explicit, inspectable authorisation record for a workflow action.

    ``simulated=True`` means no capability or side effect was executed; the
    record only states that the deterministic gates passed.
    """

    authorization_id: str = field(default_factory=lambda: str(uuid4()))
    subject_type: str = ""
    subject_id: str = ""
    allowed: bool = True
    reason: str = "authorized"
    decisions: list[dict[str, Any]] = field(default_factory=list)
    budget: dict[str, Any] | None = None
    simulated: bool = True
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return {
            "authorization_id": self.authorization_id,
            "subject_type": self.subject_type,
            "subject_id": self.subject_id,
            "allowed": self.allowed,
            "reason": self.reason,
            "decisions": list(self.decisions),
            "budget": None if self.budget is None else dict(self.budget),
            "simulated": self.simulated,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WorkflowAuthorization:
        return cls(
            authorization_id=str(raw["authorization_id"]),
            subject_type=str(raw.get("subject_type", "")),
            subject_id=str(raw.get("subject_id", "")),
            allowed=bool(raw.get("allowed", True)),
            reason=str(raw.get("reason", "authorized")),
            decisions=list(raw.get("decisions") or []),
            budget=raw.get("budget"),
            simulated=bool(raw.get("simulated", True)),
            created_at=str(raw.get("created_at") or datetime.now(UTC).isoformat()),
        )


@dataclass(slots=True)
class DailyBriefing:
    briefing_id: str = field(default_factory=lambda: str(uuid4()))
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    items: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "briefing_id": self.briefing_id,
            "generated_at": self.generated_at,
            "items": list(self.items),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DailyBriefing:
        return cls(
            briefing_id=str(raw["briefing_id"]),
            generated_at=str(raw.get("generated_at") or datetime.now(UTC).isoformat()),
            items=list(raw.get("items") or []),
        )
