"""Live scheduler for workflow triggers (Phase 13).

The scheduler is a *ticker*, not an executor. On each tick it asks the
``WorkflowManager`` to evaluate due triggers, and the manager re-checks
due-time, quiet hours, stop controls, budgets and the permission gateway before
returning an authorisation. No capability is invoked and every authorisation is
``simulated=True``.

Design constraints:

* **Fail closed.** Without a workflow manager the scheduler reports itself
  unavailable and refuses to start; it never fabricates a tick.
* **Deterministic core.** :meth:`Scheduler.run_once` takes an explicit ``now``
  and performs exactly one pass. The background thread is a thin wrapper, so
  tests drive real behaviour without sleeping.
* **No denial spam.** Eligibility (enabled, not stopped, due, budget left) is
  pre-checked with the same predicates the manager uses, so a paused or
  not-yet-due trigger does not append an authorisation record every tick. The
  manager still re-checks everything when the scheduler does fire.
* **Bounded.** A tick fires at most ``max_fires_per_tick`` triggers, history is
  a bounded deque, and one failing trigger cannot stop the others.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from orion.scheduler.models import (
    NotificationDelivery,
    SchedulerConfig,
    SchedulerOutcome,
    SchedulerStatus,
    SchedulerTick,
    TriggerEvaluation,
)
from orion.workflows.models import (
    Trigger,
    TriggerType,
    WorkflowBlockReason,
    WorkflowBudgetExceeded,
    WorkflowDenied,
)

__all__ = ["Scheduler"]

log = logging.getLogger(__name__)

_PRIORITY_RANK = {"critical": 0, "normal": 1, "low": 2}

# Schedule types the scheduler may fire on its own. MANUAL is user-initiated by
# definition, and QUIET_HOURS describes a window rather than a cadence.
_AUTO_TRIGGER_TYPES = frozenset({TriggerType.DAILY, TriggerType.SCHEDULED})


def _as_utc(value: datetime) -> datetime:
    """Normalise a datetime to UTC.

    - If the value is naive, treat it as UTC.
    - If the value is timezone-aware, convert it to UTC.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class Scheduler:
    """Background ticker that authorises due workflow triggers."""

    def __init__(
        self,
        workflow_manager: Any = None,
        *,
        config: SchedulerConfig | None = None,
        events: Any = None,
        notifier: Callable[[TriggerEvaluation], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        tray_controller: Any = None,
    ) -> None:
        self._manager = workflow_manager
        self._config = config or SchedulerConfig()
        self._events = events
        self._notifier = notifier
        self._tray_controller = tray_controller
        self._clock = clock or (lambda: datetime.now(UTC))
        self._history: deque[SchedulerTick] = deque(maxlen=self._config.history_limit)
        self._ticks = 0
        self._fired = 0
        self._blocked = 0
        self._errors = 0
        self._last_tick_at = ""
        self._last_error = ""
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # -- configuration ----------------------------------------------------

    @property
    def config(self) -> SchedulerConfig:
        return self._config

    @property
    def is_available(self) -> bool:
        manager = self._manager
        return bool(
            manager is not None
            and callable(getattr(manager, "list_triggers", None))
            and callable(getattr(manager, "fire_trigger", None))
        )

    def attach_events(self, events: Any) -> None:
        """Publish scheduler events into an existing Core event stream."""
        self._events = events

    def set_notifier(self, notifier: Callable[[TriggerEvaluation], None] | None) -> None:
        """Set (or clear) the user-facing notification sink.

        The callable runs on the scheduler thread, so a Qt consumer must hop to
        the GUI thread (``TrayController.notify`` does this with a signal).
        """
        self._notifier = notifier

    # -- lifecycle --------------------------------------------------------

    def start(self) -> bool:
        """Start the background ticker; returns whether it is now running."""
        if not self.is_available:
            log.warning("scheduler not started: workflow manager unavailable")
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="orion-scheduler", daemon=True)
            self._thread.start()
        return True

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the ticker and wait for the current tick to finish."""
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            if not thread.is_alive():
                with self._lock:
                    self._thread = None
            else:
                log.warning("scheduler thread did not stop within %.1fs", timeout)

    def wake(self) -> None:
        """Ask the ticker to run a pass now instead of waiting for the interval."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # pragma: no cover - run_once records its own errors
                log.exception("scheduler tick failed")
            self._wake.wait(self._config.interval_seconds)
            self._wake.clear()

    # -- evaluation -------------------------------------------------------

    def run_once(self, now: datetime | None = None) -> SchedulerTick:
        """Evaluate every trigger exactly once and return the tick record."""
        current = _as_utc(now or self._clock())
        started_at = current.isoformat()
        finished_at = started_at  # will be updated after evaluations
        if not self.is_available:
            tick = SchedulerTick(
                started_at=started_at,
                finished_at=finished_at,
                error="workflow manager unavailable",
            )
            self._record_tick(tick)
            return tick

        evaluations: list[TriggerEvaluation] = []
        fires = 0
        triggers = self._ordered_triggers()
        for trigger in triggers:
            skip = self._skip_reason(trigger, current, fires)
            if skip is not None:
                evaluations.append(
                    self._evaluation(trigger, current, SchedulerOutcome.SKIPPED, skip)
                )
                continue
            fires += 1
            evaluations.append(self._fire(trigger, current))

        finished_at = _as_utc(self._clock()).isoformat()
        tick = SchedulerTick(
            started_at=started_at,
            finished_at=finished_at,
            evaluations=tuple(evaluations),
        )
        self._record_tick(tick)
        return tick

    def _ordered_triggers(self) -> list[Trigger]:
        triggers = list(self._manager.list_triggers())
        # Deterministic: critical work first, then by id so two ticks over the
        # same state produce the same order.
        return sorted(
            triggers,
            key=lambda trigger: (_PRIORITY_RANK.get(trigger.priority, 1), trigger.trigger_id),
        )

    def _skip_reason(self, trigger: Trigger, current: datetime, fires: int) -> str | None:
        if trigger.stopped:
            return "stopped"
        if not trigger.enabled:
            return "disabled"
        if trigger.schedule.trigger_type not in _AUTO_TRIGGER_TYPES:
            return "manual_trigger"
        if (
            trigger.quiet_hours is not None
            and trigger.priority != "critical"
            and trigger.quiet_hours.contains(current)
        ):
            return WorkflowBlockReason.QUIET_HOURS.value
        if trigger.max_runs is not None and trigger.run_count >= trigger.max_runs:
            return "max_runs"
        if trigger.budget.exhausted:
            return "budget_exhausted"
        if not trigger.schedule.is_due(current, trigger.last_fired_at):
            return WorkflowBlockReason.NOT_DUE.value
        if fires >= self._config.max_fires_per_tick:
            return "tick_limit"
        return None

    def _fire(self, trigger: Trigger, current: datetime) -> TriggerEvaluation:
        try:
            authorization = self._manager.fire_trigger(trigger.trigger_id, now=current)
        except WorkflowDenied as denied:
            evaluation = self._evaluation(
                trigger,
                current,
                SchedulerOutcome.BLOCKED,
                denied.reason.value,
                detail=denied.details,
            )
            self._publish(
                "scheduler.trigger_blocked",
                {
                    "trigger_id": trigger.trigger_id,
                    "name": trigger.name,
                    "priority": trigger.priority,
                    "reason": denied.reason.value,
                },
            )
            return evaluation
        except WorkflowBudgetExceeded as exc:
            evaluation = self._evaluation(
                trigger,
                current,
                SchedulerOutcome.BLOCKED,
                "budget_exceeded",
                detail=f"{exc.kind}: {exc.used} >= {exc.limit}",
            )
            self._publish(
                "scheduler.trigger_blocked",
                {
                    "trigger_id": trigger.trigger_id,
                    "name": trigger.name,
                    "priority": trigger.priority,
                    "reason": "budget_exceeded",
                },
            )
            return evaluation
        except Exception as exc:
            # Record the error type, never the payload: it may contain content.
            evaluation = self._evaluation(
                trigger,
                current,
                SchedulerOutcome.ERROR,
                "scheduler_error",
                detail=type(exc).__name__,
            )
            self._publish(
                "scheduler.trigger_error",
                {
                    "trigger_id": trigger.trigger_id,
                    "name": trigger.name,
                    "error": type(exc).__name__,
                },
            )
            return evaluation

        evaluation = self._evaluation(
            trigger,
            current,
            SchedulerOutcome.FIRED,
            "authorized",
            authorization_id=str(getattr(authorization, "authorization_id", "")),
            simulated=bool(getattr(authorization, "simulated", True)),
        )
        evaluation = replace(evaluation, notification=self._deliver(evaluation, current))
        self._publish(
            "scheduler.trigger_fired",
            {
                "trigger_id": trigger.trigger_id,
                "name": trigger.name,
                "priority": trigger.priority,
                "authorization_id": evaluation.authorization_id,
                "simulated": evaluation.simulated,
            },
        )
        return evaluation

    def _evaluation(
        self,
        trigger: Trigger,
        current: datetime,
        outcome: SchedulerOutcome,
        reason: str,
        *,
        detail: str = "",
        authorization_id: str = "",
        simulated: bool = True,
        notification: NotificationDelivery = NotificationDelivery.NONE,
    ) -> TriggerEvaluation:
        return TriggerEvaluation(
            trigger_id=trigger.trigger_id,
            name=trigger.name,
            outcome=outcome,
            reason=reason,
            detail=detail,
            priority=trigger.priority,
            evaluated_at=current.isoformat(),
            authorization_id=authorization_id,
            simulated=simulated,
            notification=notification,
        )

    def _deliver(self, evaluation: TriggerEvaluation, current: datetime) -> NotificationDelivery:
        notifier = self._notifier
        quiet = self._config.quiet_hours
        if quiet is not None and evaluation.priority != "critical" and quiet.contains(current):
            return NotificationDelivery.DEFERRED

        # The tray controller accepts a queued request, but cannot confirm that
        # Windows displayed it. Keep that distinction in the reported status.
        if self._tray_controller is not None:
            try:
                # QObject.notify() emits notification_requested; the TrayController
                # connects this signal to _show_notification on the GUI thread.
                delivered = self._tray_controller.notify(
                    evaluation.name,
                    evaluation.detail or "",
                    critical=(evaluation.priority == "critical"),
                )
                if delivered:
                    return NotificationDelivery.REQUESTED
                return NotificationDelivery.UNAVAILABLE
            except Exception:
                log.warning(
                    "scheduler tray notification failed for trigger %s", evaluation.trigger_id
                )
                return NotificationDelivery.FAILED

        # Fall back to the user-provided notifier.
        if notifier is None:
            return NotificationDelivery.UNAVAILABLE
        try:
            notifier(evaluation)
        except Exception:
            log.warning("scheduler notifier failed for trigger %s", evaluation.trigger_id)
            return NotificationDelivery.FAILED
        return NotificationDelivery.REQUESTED

    def _publish(self, event_type: str, payload: dict[str, object]) -> None:
        if self._events is None:
            return
        try:
            self._events.publish(event_type, payload)
        except Exception:  # pragma: no cover - a stream failure must not kill a tick
            log.warning("scheduler event publish failed: %s", event_type)

    # -- records ----------------------------------------------------------

    def _record_tick(self, tick: SchedulerTick) -> None:
        with self._lock:
            self._history.append(tick)
            self._ticks += 1
            self._fired += tick.fired
            self._blocked += tick.blocked
            self._errors += tick.errors
            self._last_tick_at = tick.finished_at or tick.started_at
            if tick.error:
                self._last_error = tick.error
            elif tick.errors:
                self._last_error = "one or more triggers raised"

    def list_recent(self, limit: int | None = None) -> tuple[SchedulerTick, ...]:
        with self._lock:
            ticks = tuple(self._history)
        if limit is None:
            return ticks
        if limit < 0:
            raise ValueError("limit must be non-negative")
        return ticks[-limit:] if limit else ()

    def status(self) -> SchedulerStatus:
        thread = self._thread
        with self._lock:
            return SchedulerStatus(
                available=self.is_available,
                running=bool(thread is not None and thread.is_alive()),
                interval_seconds=self._config.interval_seconds,
                ticks=self._ticks,
                fired=self._fired,
                blocked=self._blocked,
                errors=self._errors,
                last_tick_at=self._last_tick_at,
                last_error=self._last_error,
            )

    def health_check(self) -> Any:
        """Report the scheduler's real state for the Core health snapshot."""
        from orion.core.health import HealthCheck, HealthStatus  # local to avoid circular import

        if not self.is_available:
            return HealthCheck(
                name="scheduler",
                status=HealthStatus.FAILED,
                detail="workflow manager unavailable",
            )
        status = self.status()
        if not status.running:
            return HealthCheck(
                name="scheduler",
                status=HealthStatus.DEGRADED,
                detail="not started",
            )
        if status.last_error:
            return HealthCheck(
                name="scheduler",
                status=HealthStatus.DEGRADED,
                detail=f"running; last error: {status.last_error}",
            )
        return HealthCheck(
            name="scheduler",
            status=HealthStatus.OK,
            detail=(
                f"running; interval={status.interval_seconds:g}s; "
                f"ticks={status.ticks}; fired={status.fired}; blocked={status.blocked}"
            ),
        )
