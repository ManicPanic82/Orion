"""Durable workflow state: reviewed definitions, budgets and audit survive restart."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from orion.permissions import AutonomyMode, PermissionGateway, PermissionGrant
from orion.workflows import (
    Budget,
    Goal,
    Procedure,
    ReviewState,
    Schedule,
    Trigger,
    TriggerType,
    WorkflowBudgetExceeded,
    WorkflowDenied,
    WorkflowManager,
)
from orion.workflows.store import WorkflowStore, WorkflowStoreError


def _gateway(*permissions: str) -> PermissionGateway:
    gateway = PermissionGateway(mode=AutonomyMode.INDEPENDENT)
    for permission in permissions:
        gateway.add_grant(
            PermissionGrant(capability_id=permission, action=permission, resource="*", scope="*")
        )
    return gateway


def _store(path: Path) -> WorkflowStore:
    return WorkflowStore(path)


def test_workflow_store_roundtrip_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "workflows.db"
    store = _store(path)
    procedure = Procedure(
        procedure_id="p1", name="Review me", steps=[{"action": "inspect"}], permissions=["cap.read"]
    )
    store.save_object("procedure", procedure.procedure_id, procedure.as_dict())
    store.append_authorization(
        {"authorization_id": "a1", "subject_type": "procedure", "subject_id": "p1", "allowed": True}
    )
    store.append_briefing({"briefing_id": "b1", "items": [{"title": "today"}]})
    store.close()

    reopened = _store(path)
    objects = reopened.load_objects()
    assert objects["procedure"]["p1"]["name"] == "Review me"
    assert reopened.load_authorizations()[0]["authorization_id"] == "a1"
    assert reopened.load_briefings()[0]["briefing_id"] == "b1"
    reopened.close()


def test_workflow_manager_restores_review_state_budgets_and_audit(tmp_path: Path) -> None:
    path = tmp_path / "workflows.db"
    store = _store(path)
    gateway = _gateway("cap.read")
    manager = WorkflowManager(permission_gateway=gateway, store=store)

    procedure = Procedure(
        procedure_id="p1",
        name="Reviewed procedure",
        steps=[{"action": "inspect"}],
        permissions=["cap.read"],
        review_state=ReviewState.PENDING,
        enabled=False,
    )
    manager.register_procedure(procedure)
    manager.approve_procedure("p1")
    goal = Goal(
        goal_id="g1",
        name="Bounded goal",
        scope="workspace",
        permissions=["cap.read"],
        budget_calls=2,
        budget_tokens=100,
        budget_seconds=10,
    )
    manager.create_goal(goal)
    manager.run_goal("g1", calls=1)
    trigger = Trigger(
        trigger_id="t1",
        name="Manual trigger",
        procedure_id="p1",
        scope="workspace",
        schedule=Schedule(trigger_type=TriggerType.MANUAL),
        budget=Budget(max_calls=2),
    )
    manager.register_trigger(trigger)
    manager.fire_trigger("t1")
    manager.generate_briefing([{"title": "brief"}])
    assert len(manager.list_authorizations()) == 2
    store.close()

    restored = WorkflowManager(permission_gateway=gateway, store=_store(path))
    assert restored.get_procedure("p1").review_state is ReviewState.APPROVED
    assert restored.get_procedure("p1").enabled is True
    assert restored.get_goal("g1").last_run_at is not None
    assert restored.get_trigger("t1").run_count == 1
    assert restored.get_trigger("t1").budget.used_calls == 1
    assert len(restored.list_authorizations()) == 2
    assert all(record.simulated for record in restored.list_authorizations())
    assert restored.last_briefing() is not None
    # The spent goal budget is restored, so a second call still obeys its cap.
    restored.run_goal("g1", calls=1)
    with pytest.raises(WorkflowBudgetExceeded):
        restored.run_goal("g1", calls=1)


def test_revoke_survives_restart_and_blocks_authorization(tmp_path: Path) -> None:
    path = tmp_path / "workflows.db"
    gateway = _gateway("cap.read")
    first = WorkflowManager(permission_gateway=gateway, store=_store(path))
    first.register_procedure(
        Procedure(
            procedure_id="p1",
            name="Revocable",
            steps=[{"action": "inspect"}],
            permissions=["cap.read"],
            review_state=ReviewState.APPROVED,
            enabled=True,
        )
    )
    assert first.execute_procedure("p1").allowed is True
    first.revoke_procedure("p1")

    second = WorkflowManager(permission_gateway=gateway, store=_store(path))
    assert second.get_procedure("p1").review_state is ReviewState.REVOKED
    with pytest.raises(WorkflowDenied):
        second.execute_procedure("p1")


def test_corrupt_store_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "workflows.db"
    store = _store(path)
    store.save_object("procedure", "p1", Procedure(procedure_id="p1").as_dict())
    store.close()
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE workflow_objects SET payload=? WHERE kind=? AND object_id=?",
            ("{not json", "procedure", "p1"),
        )

    with pytest.raises(WorkflowStoreError):
        WorkflowManager(permission_gateway=_gateway(), store=_store(path))


def test_workflow_objects_are_validated_on_restore(tmp_path: Path) -> None:
    path = tmp_path / "workflows.db"
    store = _store(path)
    payload = json.loads(
        json.dumps(Procedure(procedure_id="p1", name="x", steps=[{"action": "a"}]).as_dict())
    )
    payload["review_state"] = "not-a-state"
    store.save_object("procedure", "p1", payload)
    store.close()

    with pytest.raises(ValueError):
        WorkflowManager(permission_gateway=_gateway(), store=_store(path))
