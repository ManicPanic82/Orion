"""Tests for workflow permission enforcement, budgets and triggers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from orion.permissions import AutonomyMode, PermissionGateway, PermissionGrant
from orion.workflows import (
    Budget,
    Goal,
    Procedure,
    QuietHours,
    ReviewState,
    Schedule,
    Trigger,
    TriggerType,
    WorkflowBudgetExceeded,
    WorkflowDenied,
    WorkflowManager,
)


def _gateway(*permissions: str) -> PermissionGateway:
    gateway = PermissionGateway(mode=AutonomyMode.INDEPENDENT)
    for permission in permissions:
        gateway.add_grant(
            PermissionGrant(
                capability_id=permission,
                action=permission,
                resource="*",
                scope="*",
            )
        )
    return gateway


def _procedure(*permissions: str) -> Procedure:
    return Procedure(
        name="Approved procedure",
        steps=[{"action": "inspect"}],
        permissions=list(permissions),
        capability_ids=["cap.inspect"],
        review_state=ReviewState.APPROVED,
        enabled=True,
    )


def test_procedure_requires_review_and_gateway() -> None:
    manager = WorkflowManager(permission_gateway=_gateway("cap.inspect"))
    procedure = _procedure("cap.inspect")
    procedure.review_state, procedure.enabled = ReviewState.PENDING, False
    manager.register_procedure(procedure)
    with pytest.raises(WorkflowDenied) as pending:
        manager.execute_procedure(procedure.procedure_id)
    assert pending.value.reason.value == "not_approved"

    manager.approve_procedure(procedure.procedure_id)
    authorization = manager.execute_procedure(procedure.procedure_id)
    assert authorization.allowed is True
    assert authorization.simulated is True  # no side effect was executed
    assert authorization.decisions[0]["decision"] == "allow"


def test_missing_gateway_denies_execution() -> None:
    manager = WorkflowManager()
    procedure = _procedure("cap.inspect")
    manager.register_procedure(procedure)
    with pytest.raises(WorkflowDenied) as denied:
        manager.execute_procedure(procedure.procedure_id)
    assert denied.value.reason.value == "no_gateway"
    assert manager.list_authorizations()[-1].allowed is False


def test_permission_change_affects_saved_procedure() -> None:
    gateway = _gateway("cap.inspect")
    manager = WorkflowManager(permission_gateway=gateway)
    procedure = _procedure("cap.inspect")
    manager.register_procedure(procedure)
    assert manager.execute_procedure(procedure.procedure_id).allowed is True

    manager.update_permissions(procedure.procedure_id, ["cap.write"])
    with pytest.raises(WorkflowDenied) as denied:
        manager.execute_procedure(procedure.procedure_id)
    assert denied.value.reason.value == "gateway_denied"
    assert manager.list_authorizations()[-1].decisions[0]["decision"] == "deny"


def test_disabled_capability_blocks_procedure() -> None:
    manager = WorkflowManager(permission_gateway=_gateway("cap.inspect"))
    procedure = _procedure("cap.inspect")
    manager.register_procedure(procedure)
    with pytest.raises(WorkflowDenied) as denied:
        manager.execute_procedure(
            procedure.procedure_id, capability_available=lambda _capability: False
        )
    assert denied.value.reason.value == "capability_unavailable"


def test_goal_budget_exhaustion_is_explicit() -> None:
    manager = WorkflowManager(permission_gateway=_gateway("cap.goal"))
    goal = Goal(
        name="Bounded goal", budget_calls=2, permissions=["cap.goal"], scope="project:orion"
    )
    manager.create_goal(goal)
    assert manager.run_goal(goal.goal_id, tokens=5).budget["used_calls"] == 1
    assert manager.run_goal(goal.goal_id, tokens=5).budget["used_tokens"] == 10

    with pytest.raises(WorkflowBudgetExceeded) as exhausted:
        manager.run_goal(goal.goal_id)
    assert exhausted.value.kind == "calls"
    assert manager.list_authorizations()[-1].reason == "budget_exceeded"
    assert goal.last_run_at is not None


def test_goal_inherits_linked_procedure_permissions() -> None:
    manager = WorkflowManager(permission_gateway=_gateway("cap.goal"))
    procedure = _procedure("cap.write")
    manager.register_procedure(procedure)
    goal = Goal(
        name="Goal with procedure",
        permissions=["cap.goal"],
        procedure_ids=[procedure.procedure_id],
        scope="project:orion",
    )
    manager.create_goal(goal)
    with pytest.raises(WorkflowDenied) as denied:
        manager.run_goal(goal.goal_id)
    assert denied.value.reason.value == "gateway_denied"


def test_goal_stop_control_is_immediate() -> None:
    manager = WorkflowManager(permission_gateway=_gateway("cap.goal"))
    goal = Goal(name="Stoppable", permissions=["cap.goal"], scope="project:orion")
    manager.create_goal(goal)
    manager.pause_goal(goal.goal_id)
    with pytest.raises(WorkflowDenied) as paused:
        manager.run_goal(goal.goal_id)
    assert paused.value.reason.value == "disabled"

    manager.resume_goal(goal.goal_id)
    manager.disable_goal(goal.goal_id)
    with pytest.raises(WorkflowDenied) as stopped:
        manager.run_goal(goal.goal_id)
    assert stopped.value.reason.value == "stopped"


def _trigger(**kwargs: object) -> Trigger:
    values: dict[str, object] = {
        "goal_id": "goal-1",
        "scope": "project:orion",
        "schedule": Schedule(trigger_type=TriggerType.MANUAL),
        "budget": Budget(max_calls=5),
    }
    values.update(kwargs)
    return Trigger(**values)  # type: ignore[arg-type]


def _manager_with_goal() -> WorkflowManager:
    manager = WorkflowManager(permission_gateway=_gateway("cap.goal"))
    manager.create_goal(
        Goal(
            goal_id="goal-1",
            name="Goal",
            permissions=["cap.goal"],
            scope="project:orion",
            budget_calls=100,
        )
    )
    return manager


def test_trigger_respects_quiet_hours_except_critical() -> None:
    manager = _manager_with_goal()
    trigger = _trigger(
        quiet_hours=QuietHours(start_hour=22, end_hour=7),
        priority="low",
    )
    manager.register_trigger(trigger)
    night = datetime(2026, 11, 26, 23, 0, tzinfo=UTC)
    with pytest.raises(WorkflowDenied) as denied:
        manager.fire_trigger(trigger.trigger_id, now=night)
    assert denied.value.reason.value == "quiet_hours"

    trigger.priority = "critical"
    assert manager.fire_trigger(trigger.trigger_id, now=night).allowed is True


def test_trigger_respects_schedule_and_budget() -> None:
    manager = _manager_with_goal()
    daily = _trigger(schedule=Schedule(trigger_type=TriggerType.DAILY, at_hour=9))
    manager.register_trigger(daily)
    morning = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
    assert manager.fire_trigger(daily.trigger_id, now=morning).allowed is True
    with pytest.raises(WorkflowDenied) as not_due:
        manager.fire_trigger(daily.trigger_id, now=morning + timedelta(hours=1))
    assert not_due.value.reason.value == "not_due"

    bounded = _trigger(budget=Budget(max_calls=1))
    manager.register_trigger(bounded)
    assert manager.fire_trigger(bounded.trigger_id, now=morning).allowed is True
    with pytest.raises(WorkflowBudgetExceeded) as exhausted:
        manager.fire_trigger(bounded.trigger_id, now=morning)
    assert exhausted.value.kind == "calls"


def test_stopped_trigger_cannot_resume_or_fire() -> None:
    manager = _manager_with_goal()
    trigger = _trigger()
    manager.register_trigger(trigger)
    manager.stop_trigger(trigger.trigger_id)
    with pytest.raises(WorkflowDenied) as stopped:
        manager.fire_trigger(trigger.trigger_id)
    assert stopped.value.reason.value == "stopped"
    with pytest.raises(WorkflowDenied):
        manager.resume_trigger(trigger.trigger_id)


def test_trigger_without_gateway_denies_even_when_due() -> None:
    manager = WorkflowManager()
    manager.create_goal(
        Goal(goal_id="goal-1", name="Goal", permissions=["cap.goal"], scope="project:orion")
    )
    trigger = manager.register_trigger(_trigger())
    with pytest.raises(WorkflowDenied) as denied:
        manager.fire_trigger(trigger.trigger_id)
    assert denied.value.reason.value == "no_gateway"
    assert trigger.run_count == 0


def test_concurrent_trigger_firings_cannot_exceed_run_or_budget_limits() -> None:
    manager = _manager_with_goal()
    trigger = _trigger(budget=Budget(max_calls=1), max_runs=1)
    manager.register_trigger(trigger)
    now = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)

    def fire() -> str:
        try:
            return "allowed" if manager.fire_trigger(trigger.trigger_id, now=now).allowed else "denied"
        except WorkflowBudgetExceeded:
            return "budget_exceeded"

    with ThreadPoolExecutor(max_workers=12) as executor:
        outcomes = list(executor.map(lambda _index: fire(), range(24)))

    assert outcomes.count("allowed") == 1
    assert outcomes.count("budget_exceeded") == 23
    assert trigger.run_count == 1
    assert trigger.budget.used_calls == 1
