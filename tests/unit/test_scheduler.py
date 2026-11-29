"""Deterministic tests for the Phase 13 trigger ticker."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from types import SimpleNamespace

from orion.scheduler import (
    NotificationDelivery,
    Scheduler,
    SchedulerConfig,
    SchedulerOutcome,
)
from orion.workflows import Schedule, Trigger, TriggerType


class _Manager:
    def __init__(self, triggers: list[Trigger]) -> None:
        self.triggers = triggers
        self.fired: list[str] = []

    def list_triggers(self) -> list[Trigger]:
        return list(self.triggers)

    def fire_trigger(self, trigger_id: str, *, now: datetime) -> SimpleNamespace:
        self.fired.append(trigger_id)
        return SimpleNamespace(authorization_id=f"auth-{trigger_id}", simulated=True)


def _trigger(name: str, *, priority: str = "normal") -> Trigger:
    return Trigger(
        name=name,
        goal_id="goal",
        scope="project:orion",
        priority=priority,
        schedule=Schedule(trigger_type=TriggerType.DAILY, at_hour=9),
    )


def test_scheduler_fires_due_trigger_as_simulated_authorization() -> None:
    now = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
    trigger = _trigger("Morning")
    manager = _Manager([trigger])
    scheduler = Scheduler(manager, clock=lambda: now)

    tick = scheduler.run_once(now)

    assert manager.fired == [trigger.trigger_id]
    assert tick.fired == 1
    assert tick.evaluations[0].outcome is SchedulerOutcome.FIRED
    assert tick.evaluations[0].simulated is True
    assert tick.evaluations[0].authorization_id == f"auth-{trigger.trigger_id}"
    assert tick.started_at == tick.finished_at == now.isoformat()


def test_scheduler_orders_priority_and_enforces_tick_limit() -> None:
    now = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
    low = _trigger("Low", priority="low")
    critical = _trigger("Critical", priority="critical")
    normal = _trigger("Normal")
    manager = _Manager([low, normal, critical])
    scheduler = Scheduler(
        manager,
        config=SchedulerConfig(max_fires_per_tick=1),
        clock=lambda: now,
    )

    tick = scheduler.run_once(now)

    assert manager.fired == [critical.trigger_id]
    assert tick.evaluations[0].trigger_id == critical.trigger_id
    assert tick.evaluations[1].reason == "tick_limit"
    assert tick.evaluations[2].reason == "tick_limit"


def test_scheduler_reports_notification_request_without_claiming_display() -> None:
    now = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
    manager = _Manager([_trigger("Morning")])
    requests: list[str] = []
    scheduler = Scheduler(
        manager,
        notifier=lambda evaluation: requests.append(evaluation.name),
        clock=lambda: now,
    )

    tick = scheduler.run_once(now)

    assert requests == ["Morning"]
    assert tick.evaluations[0].notification is NotificationDelivery.REQUESTED


def test_scheduler_distinguishes_missing_and_failed_notification_sink() -> None:
    now = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
    no_sink = Scheduler(_Manager([_trigger("No sink")]), clock=lambda: now)
    failed_sink = Scheduler(
        _Manager([_trigger("Failure")]),
        notifier=lambda _evaluation: (_ for _ in ()).throw(RuntimeError("hidden detail")),
        clock=lambda: now,
    )

    unavailable = no_sink.run_once(now).evaluations[0]
    failed = failed_sink.run_once(now).evaluations[0]

    assert unavailable.notification is NotificationDelivery.UNAVAILABLE
    assert failed.notification is NotificationDelivery.FAILED
    assert "hidden detail" not in failed.detail


def test_scheduler_skips_trigger_outside_its_due_window() -> None:
    now = datetime(2026, 11, 27, 8, 59, tzinfo=UTC)
    trigger = _trigger("Not due")
    manager = _Manager([trigger])
    scheduler = Scheduler(manager, clock=lambda: now)

    tick = scheduler.run_once(now)

    assert manager.fired == []
    assert tick.skipped == 1
    assert tick.evaluations[0].reason == "not_due"


def test_scheduler_background_thread_stops_cleanly() -> None:
    tick_seen = threading.Event()

    class _ObservedManager(_Manager):
        def list_triggers(self) -> list[Trigger]:
            tick_seen.set()
            return []

    scheduler = Scheduler(
        _ObservedManager([]),
        config=SchedulerConfig(interval_seconds=60),
    )

    assert scheduler.start() is True
    assert tick_seen.wait(timeout=1)
    scheduler.stop(timeout=1)

    assert scheduler.status().running is False


def test_scheduler_fails_closed_without_manager() -> None:
    scheduler = Scheduler()

    assert scheduler.start() is False
    tick = scheduler.run_once(datetime(2026, 11, 27, 9, 0, tzinfo=UTC))
    assert tick.error == "workflow manager unavailable"
    assert scheduler.health_check().detail == "workflow manager unavailable"
