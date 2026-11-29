"""Scheduler models: configuration, per-trigger evaluation records and status.

The scheduler never executes a capability. A firing is an *authorisation*: the
``WorkflowManager`` re-checks due-time, quiet hours, stop controls, budgets and
the permission gateway, and returns a ``simulated=True`` record. These models
make that boundary visible instead of presenting a scheduled action as done.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import uuid4

from orion.workflows.models import QuietHours

__all__ = [
    "NotificationDelivery",
    "SchedulerConfig",
    "SchedulerOutcome",
    "SchedulerStatus",
    "SchedulerTick",
    "TriggerEvaluation",
]


class SchedulerOutcome(StrEnum):
    """What the scheduler did with one trigger during one tick."""

    FIRED = "fired"
    """The manager authorised the firing; no capability was executed."""

    BLOCKED = "blocked"
    """A real gate (gateway, review, budget) refused the firing."""

    SKIPPED = "skipped"
    """The trigger was not eligible for automatic firing this tick."""

    ERROR = "error"
    """The manager raised an unexpected error; other triggers still ran."""


class NotificationDelivery(StrEnum):
    """What is known about a notification request's delivery."""

    REQUESTED = "requested"
    """A configured notification sink accepted the request; display is unverified."""
    DEFERRED = "deferred"
    """Quiet hours deferred a non-critical notification."""

    UNAVAILABLE = "unavailable"
    """No notifier is configured; nothing was shown and nothing was claimed."""

    FAILED = "failed"
    """The notifier raised; the firing itself still stands."""

    NONE = "none"
    """Nothing to notify (the trigger did not fire)."""


@dataclass(frozen=True, slots=True)
class SchedulerConfig:
    """Bounded scheduler settings.

    ``quiet_hours`` is Quiet Intelligence mode: non-critical *notifications* are
    deferred inside the window. Critical notifications are never suppressed and
    per-trigger quiet hours still gate firing itself in the workflow manager.
    """

    interval_seconds: float = 30.0
    quiet_hours: QuietHours | None = None
    max_fires_per_tick: int = 10
    history_limit: int = 200

    def __post_init__(self) -> None:
        if self.interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        if self.max_fires_per_tick < 1:
            raise ValueError("max_fires_per_tick must be at least 1")
        if self.history_limit < 1:
            raise ValueError("history_limit must be at least 1")

    def as_dict(self) -> dict[str, Any]:
        return {
            "interval_seconds": self.interval_seconds,
            "quiet_hours": None if self.quiet_hours is None else self.quiet_hours.as_dict(),
            "max_fires_per_tick": self.max_fires_per_tick,
            "history_limit": self.history_limit,
        }


@dataclass(frozen=True, slots=True)
class TriggerEvaluation:
    """Inspectable result of evaluating one trigger once."""

    trigger_id: str
    name: str
    outcome: SchedulerOutcome
    reason: str
    detail: str = ""
    priority: str = "normal"
    evaluated_at: str = ""
    authorization_id: str = ""
    simulated: bool = True
    notification: NotificationDelivery = NotificationDelivery.NONE

    def as_dict(self) -> dict[str, Any]:
        return {
            "trigger_id": self.trigger_id,
            "name": self.name,
            "outcome": self.outcome.value,
            "reason": self.reason,
            "detail": self.detail,
            "priority": self.priority,
            "evaluated_at": self.evaluated_at,
            "authorization_id": self.authorization_id,
            "simulated": self.simulated,
            "notification": self.notification.value,
        }


@dataclass(frozen=True, slots=True)
class SchedulerTick:
    """One pass over the registered triggers."""

    tick_id: str = field(default_factory=lambda: str(uuid4()))
    started_at: str = ""
    finished_at: str = ""
    evaluations: tuple[TriggerEvaluation, ...] = ()
    error: str = ""

    @property
    def fired(self) -> int:
        return sum(1 for item in self.evaluations if item.outcome is SchedulerOutcome.FIRED)

    @property
    def blocked(self) -> int:
        return sum(1 for item in self.evaluations if item.outcome is SchedulerOutcome.BLOCKED)

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.evaluations if item.outcome is SchedulerOutcome.SKIPPED)

    @property
    def errors(self) -> int:
        return sum(1 for item in self.evaluations if item.outcome is SchedulerOutcome.ERROR)

    def as_dict(self) -> dict[str, Any]:
        return {
            "tick_id": self.tick_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "evaluations": [item.as_dict() for item in self.evaluations],
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class SchedulerStatus:
    """Honest snapshot of the scheduler's real state."""

    available: bool
    running: bool
    interval_seconds: float
    ticks: int = 0
    fired: int = 0
    blocked: int = 0
    errors: int = 0
    last_tick_at: str = ""
    last_error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "running": self.running,
            "interval_seconds": self.interval_seconds,
            "ticks": self.ticks,
            "fired": self.fired,
            "blocked": self.blocked,
            "errors": self.errors,
            "last_tick_at": self.last_tick_at,
            "last_error": self.last_error,
        }
