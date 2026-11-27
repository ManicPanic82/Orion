"""Core health checks must probe real state, not report constant OK."""

from __future__ import annotations

from pathlib import Path

from orion.core.health import HealthStatus
from orion.core.service import OrionCore
from orion.core.services import build_default_services


def test_task_probe_failure_is_reported(tmp_path: Path, monkeypatch) -> None:
    services = build_default_services(db_path=tmp_path / "orion.db")

    def _unavailable() -> list:
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(services.task_manager, "list_tasks", _unavailable)
    core = OrionCore(services=services)
    core.start()
    try:
        checks = {check.name: check for check in core.health().checks}
        assert checks["tasks"].status is HealthStatus.FAILED
        assert "RuntimeError" in checks["tasks"].detail
    finally:
        core.stop()


def test_agent_probe_reports_the_actual_planner(tmp_path: Path) -> None:
    core = OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    core.start()
    try:
        checks = {check.name: check for check in core.health().checks}
        assert checks["agent"].status is HealthStatus.OK
        assert "MockPlanner" in checks["agent"].detail
        assert "mock" in checks["agent"].detail.lower()
        assert "tasks" in checks["tasks"].detail
    finally:
        core.stop()


def test_process_probe_reports_lifecycle_state(tmp_path: Path) -> None:
    core = OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    core.start()
    running = {check.name: check for check in core.health().checks}["process"]
    assert "starting" in running.detail or "ready" in running.detail
    core.stop()
    stopped = {check.name: check for check in core.health().checks}["process"]
    assert "stopped" in stopped.detail
