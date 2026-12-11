"""Tests for the Core-backed state provider."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.state.models import EventRecord, StatusKind
from orion.ui.core_state_provider import CoreStateProvider


def test_core_state_provider_labels_mock_pipeline(tmp_path: Path) -> None:
    provider = CoreStateProvider(
        core=OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    )
    # Core wiring is real, but the planner and model host are mocks.
    assert provider.is_mock is False
    snapshot = provider.snapshot()
    assert snapshot.is_mock is False
    assert snapshot.agent.kind is StatusKind.OPERATIONAL
    assert "rule-based" in snapshot.agent.detail.lower()


def test_core_state_provider_submission_requires_explicit_plan_approval(tmp_path: Path) -> None:
    provider = CoreStateProvider(
        core=OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    )
    provider.start()
    try:
        snapshot = provider.snapshot()
        assert snapshot.model.kind is StatusKind.DEGRADED
        assert snapshot.agent.kind is StatusKind.OPERATIONAL
        assert snapshot.tasks == ()

        result = provider.submit_command("echo hello", "req-1")
        assert result.accepted is True
        assert result.simulated is False
        assert result.request_id == "req-1"

        snapshot = provider.snapshot()
        deadline = time.monotonic() + 3
        while snapshot.tasks and snapshot.tasks[0].state.value not in {
            "awaiting_approval",
            "failed",
        }:
            assert time.monotonic() < deadline, "task did not finish"
            time.sleep(0.01)
            snapshot = provider.snapshot()
        assert len(snapshot.tasks) == 1
        assert snapshot.tasks[0].task_id
        assert snapshot.tasks[0].state.value == "awaiting_approval"
        assert snapshot.tasks[0].plan_hash
        assert snapshot.tasks[0].approval_status == "pending"
        provider.approve_task(snapshot.tasks[0].task_id, snapshot.tasks[0].plan_hash)
        deadline = time.monotonic() + 3
        while provider.snapshot().tasks[0].state.value not in {"completed", "failed"}:
            assert time.monotonic() < deadline, "approved task did not finish"
            time.sleep(0.01)
        assert provider.snapshot().tasks[0].state.value == "completed"
    finally:
        provider.stop()


def test_core_state_provider_rejects_empty_command(tmp_path: Path) -> None:
    provider = CoreStateProvider(
        core=OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    )
    result = provider.submit_command("   ", "req-2")
    assert result.accepted is False
    assert result.simulated is False


def test_core_state_provider_reports_the_gateway_autonomy_mode(tmp_path: Path) -> None:
    from orion.autonomy import AutonomyLevel, configure_policy
    from orion.permissions.models import AutonomyMode

    provider = CoreStateProvider(
        core=OrionCore(
            services=build_default_services(
                db_path=tmp_path / "orion.db", autonomy=AutonomyMode.RESTRICTED
            )
        )
    )
    assert provider.autonomy_mode() == "restricted"
    assert provider.autonomy_policy_display() == ""

    default = CoreStateProvider(
        core=OrionCore(services=build_default_services(db_path=tmp_path / "default.db"))
    )
    assert default.autonomy_mode() == "supervised"

    policy = CoreStateProvider(
        core=OrionCore(
            services=build_default_services(
                db_path=tmp_path / "policy.db",
                autonomy_policy=configure_policy(level=AutonomyLevel.LIMITED),
            )
        )
    )
    assert policy.autonomy_mode() == "supervised"
    assert "Limited (Level 2)" in policy.autonomy_policy_display()


# -- push events -----------------------------------------------------------


def test_embedded_provider_pushes_core_events_and_backfills_startup(tmp_path: Path) -> None:
    core = OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    provider = CoreStateProvider(core=core)
    provider.start()
    received: list[EventRecord] = []
    try:
        unsubscribe = provider.subscribe_events(received.append)

        # Backfilled retained events include Core's real startup notification.
        assert any(record.message.startswith("core.started") for record in received)

        event = core.publish("task.updated", {"task_id": "t-1", "state": "running"})
        assert received[-1].event_id == event.event_id
        assert received[-1].message == "task.updated (#2) task_id=t-1 state=running"
        assert provider.snapshot().events[-1].event_id == event.event_id

        # Duplicate delivery is tolerated by event id.
        core.event_stream().publish("task.updated", {"task_id": "t-1"}, event_id=event.event_id)
        assert sum(1 for record in received if record.event_id == event.event_id) == 1

        unsubscribe()
        core.publish("task.updated", {"task_id": "t-2", "state": "running"})
        assert all("t-2" not in record.message for record in received)
    finally:
        core.stop()


def test_remote_provider_refuses_push_without_streaming_support(tmp_path: Path) -> None:
    class FakeClient:
        def snapshot(self):
            raise AssertionError("not used")

    provider = CoreStateProvider(client=FakeClient())  # type: ignore[arg-type]

    with pytest.raises(RuntimeError) as raised:
        provider.subscribe_events(lambda record: None)
    assert "stream" in str(raised.value).lower()


def test_core_publishes_task_lifecycle_notifications(tmp_path: Path) -> None:
    core = OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    core.start()
    try:
        core.submit_objective("echo hello")
        deadline = time.monotonic() + 5
        types: list[str] = []
        while time.monotonic() < deadline:
            types = [event.type for event in core.events.since(0, 200).events]
            if "task.updated" in types:
                break
            time.sleep(0.01)
        assert "objective.submitted" in types
        assert "task.queued" in types
        assert "task.updated" in types
    finally:
        core.stop()
