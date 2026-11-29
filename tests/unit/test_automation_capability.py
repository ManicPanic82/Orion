"""Security regressions for the automation capability bridge.

The automation capability is ``self_authorizing``: the capability layer does
not consume the gateway approval, because the hardened automation executor
performs the single decision. These tests prove that skipping the duplicate
decision does not create a bypass.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from orion.automation import AutomationConfig, create_automation_service
from orion.capabilities.automation import AutomationCapabilities
from orion.capabilities.executor import CapabilityExecutor
from orion.capabilities.registry import CapabilityRegistry
from orion.permissions import AutonomyMode, PermissionGateway
from orion.tasks.models import TaskStep


def _fixture(tmp_path: Path):
    gateway = PermissionGateway(mode=AutonomyMode.SUPERVISED)
    service = create_automation_service(
        AutomationConfig(
            approved_roots=[str(tmp_path)],
            allowed_executables={sys.executable},
            permission_gateway=gateway,
        )
    )
    registry = CapabilityRegistry()
    AutomationCapabilities(service).register(registry)
    executor = CapabilityExecutor(registry, gateway, allowed_executables={sys.executable})
    return gateway, service, executor, registry


def _step(tmp_path: Path, *, script: str = "print('bridge-ok')") -> TaskStep:
    return TaskStep(
        task_id="task-1",
        step_id="step-1",
        capability_id="automation.execute",
        input={
            "executable": sys.executable,
            "args": ["-c", script],
            "working_dir": str(tmp_path),
            "timeout_s": 20,
        },
    )


def test_automation_capability_is_self_authorizing(tmp_path: Path) -> None:
    _, _, _, registry = _fixture(tmp_path)
    capability = registry.get("automation.execute")
    assert capability.self_authorizing is True
    assert capability.approval_args is not None
    assert capability.risk.value == "high"
    assert capability.idempotency.value == "non_idempotent"


def test_execution_without_approval_fails_closed(tmp_path: Path) -> None:
    marker = tmp_path / "must-not-exist.txt"
    gateway, service, executor, _ = _fixture(tmp_path)
    step = _step(tmp_path, script=f"open(r'{marker}', 'w').write('ran')")

    result = executor.execute(step)
    assert result["success"] is False
    assert result["error_code"] == "permission_denied"
    assert not marker.exists()
    # The automation service audited the denial; no process started.
    assert service.audit_records()[-1].outcome == "denied"
    assert gateway.decide("automation.execute", "*").decision.value == "require_approval"


def test_plan_approval_binds_the_resolved_request(tmp_path: Path) -> None:
    gateway, service, executor, _ = _fixture(tmp_path)
    step = _step(tmp_path)

    approval_ids = executor.prepare_plan_approvals(step)
    assert len(approval_ids) == 1
    approval = gateway.get_approval(approval_ids[0])
    assert approval.task_id == "task-1"
    assert approval.step_id == "step-1"
    assert approval.resource == "*"
    assert approval.one_time is True

    result = executor.execute(step)
    assert result["success"] is True
    assert "bridge-ok" in result["output"]["stdout"]
    assert service.audit_records()[-1].outcome == "completed"
    # The one-time approval was consumed by the automation executor.
    assert gateway.get_approval(approval_ids[0]).status.value == "consumed"


def test_tampered_step_after_approval_is_denied(tmp_path: Path) -> None:
    marker = tmp_path / "tampered.txt"
    gateway, service, executor, _ = _fixture(tmp_path)
    step = _step(tmp_path)
    approval_ids = executor.prepare_plan_approvals(step)

    step.input["args"] = ["-c", f"open(r'{marker}', 'w').write('tampered')"]
    result = executor.execute(step)

    assert result["success"] is False
    assert result["error_code"] == "permission_denied"
    assert not marker.exists()
    assert gateway.get_approval(approval_ids[0]).status.value == "approved"
    assert service.audit_records()[-1].outcome == "denied"


def test_non_allowlisted_executable_is_rejected_at_plan_time(tmp_path: Path) -> None:
    _, _, executor, _ = _fixture(tmp_path)
    step = TaskStep(
        task_id="task-1",
        step_id="step-1",
        capability_id="automation.execute",
        input={"executable": "definitely-not-allowlisted.exe", "working_dir": str(tmp_path)},
    )
    with pytest.raises(ValueError, match="not allowlisted"):
        executor.validate_plan_step(step)
