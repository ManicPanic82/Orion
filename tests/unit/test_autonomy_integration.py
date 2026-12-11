"""One autonomy policy, persisted and enforced by gateway and task manager."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from orion.autonomy import AutonomyLevel, configure_policy
from orion.permissions.gateway import PermissionGateway
from orion.permissions.models import AutonomyMode, PermissionDecision
from orion.permissions.store import PermissionStore
from orion.tasks import InMemoryTaskRepository, TaskManager
from orion.tasks.manager import TaskOperationError
from orion.tasks.models import TaskStep


def _gateway(db: Path | None = None, **kwargs) -> PermissionGateway:
    return PermissionGateway(
        store=PermissionStore(db) if db is not None else None,
        **kwargs,
    )


def test_policy_survives_restart_and_derives_the_gateway_mode(tmp_path: Path) -> None:
    db = tmp_path / "orion.db"
    policy = configure_policy(level=AutonomyLevel.LIMITED, max_task_budget=7)

    first = _gateway(db, mode=AutonomyMode.INDEPENDENT)
    first.set_autonomy_policy(policy)
    assert first.mode is AutonomyMode.SUPERVISED  # derived from LIMITED

    second = _gateway(db, mode=AutonomyMode.INDEPENDENT)
    restored = second.autonomy_policy
    assert restored is not None
    assert restored.level is AutonomyLevel.LIMITED
    assert restored.max_task_budget == 7
    assert second.mode is AutonomyMode.SUPERVISED

    second.set_autonomy_policy(None)
    third = _gateway(db, mode=AutonomyMode.INDEPENDENT)
    assert third.autonomy_policy is None
    assert third.mode is AutonomyMode.INDEPENDENT


def test_policy_requires_approval_for_a_listed_capability() -> None:
    gateway = _gateway(
        policy=configure_policy(
            level=AutonomyLevel.ASSISTED,
            approval_required_capabilities=("sensitive.read",),
        )
    )

    decision = gateway.decide("sensitive.read", resource="C:/private", idempotency="read_only")
    assert decision.decision is PermissionDecision.REQUIRE_APPROVAL
    assert decision.rationale_code == "autonomy_policy_approval"

    approval = gateway.request_approval(capability_id="sensitive.read", resource="C:/private")
    gateway.approve(approval.approval_id)
    allowed = gateway.decide(
        "sensitive.read",
        resource="C:/private",
        idempotency="read_only",
        approval_id=approval.approval_id,
    )
    assert allowed.decision is PermissionDecision.ALLOW


def test_policy_denies_during_quiet_hours() -> None:
    now = datetime.now()
    gateway = _gateway(
        policy=configure_policy(
            level=AutonomyLevel.ASSISTED,
            quiet_hours_start=(now - timedelta(hours=1)).strftime("%H:%M"),
            quiet_hours_end=(now + timedelta(hours=1)).strftime("%H:%M"),
        )
    )

    decision = gateway.decide("fs.write_text_file", resource="C:/workspace/a.txt")

    assert decision.decision is PermissionDecision.DENY
    assert decision.rationale_code == "autonomy_policy_denied"
    assert "quiet" in decision.details.lower()


def test_manual_policy_requests_approval_instead_of_denying() -> None:
    gateway = _gateway(policy=configure_policy(level=AutonomyLevel.MANUAL))

    decision = gateway.decide("fs.write_text_file", resource="C:/workspace/a.txt")

    assert decision.decision is PermissionDecision.REQUIRE_APPROVAL
    assert decision.rationale_code == "autonomy_policy_manual"


def test_task_manager_enforces_the_policy_budget_and_duration() -> None:
    manager = TaskManager(
        repository=InMemoryTaskRepository(),
        autonomy_policy=configure_policy(
            level=AutonomyLevel.ASSISTED,
            max_task_budget=1,
            max_execution_duration_seconds=10,
        ),
    )
    task = manager.create_task(manager.create_objective("plan limits"))
    manager.begin_proposal(task.task_id)

    with pytest.raises(TaskOperationError, match="budget"):
        manager.set_plan(
            task.task_id,
            [TaskStep(capability_id="echo"), TaskStep(capability_id="echo")],
            plan_hash="hash",
        )

    single = TaskStep(capability_id="echo", timeout_s=60.0)
    with pytest.raises(TaskOperationError, match="Duration"):
        manager.set_plan(task.task_id, [single], plan_hash="hash")


def test_default_services_share_one_policy(tmp_path: Path) -> None:
    from orion.core.services import build_default_services

    policy = configure_policy(level=AutonomyLevel.LIMITED)
    services = build_default_services(db_path=tmp_path / "orion.db", autonomy_policy=policy)

    assert services.permission_gateway.autonomy_policy == policy
    assert services.task_manager.autonomy_policy == policy
    assert services.permission_gateway.mode is AutonomyMode.SUPERVISED
