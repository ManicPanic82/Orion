"""Tests for the Core-backed state provider."""

from __future__ import annotations

import time
from pathlib import Path

from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.state.models import StatusKind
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
        while snapshot.tasks and snapshot.tasks[0].state.value not in {"awaiting_approval", "failed"}:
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
