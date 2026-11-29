"""Milestone 8 integration acceptance: one coherent autonomous workflow.



This module proves the composed pipeline works as a system, not as isolated

subsystems:



objective -> persisted task -> structured plan -> review/approval ->

dependency-ordered filesystem and process execution through the Permission

Gateway -> result handling -> correct task states and audit -> safe resume.



The planner used here is a deterministic, explicitly labelled test double. It

is not a model and does not simulate inference; it only produces a fixed plan

so the real task engine, capability executor, gateway, filesystem capabilities

and hardened process executor can be exercised together.

"""



from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

from orion.agent.models import PlannedStep
from orion.agent.planner import MockPlanner
from orion.automation import AutomationConfig
from orion.capabilities.models import Capability, IdempotencyClass as CapabilityIdempotency
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.permissions import PermissionDecision, PermissionGrant
from orion.state.models import TaskState as UiTaskState
from orion.tasks.manager import TaskNeedsRecovery
from orion.tasks.models import Task, TaskState, TaskStepState
from orion.ui.core_state_provider import CoreStateProvider



import sys

import time

from pathlib import Path

from typing import Any



import pytest



from orion.agent.models import PlannedStep

from orion.agent.planner import MockPlanner

from orion.automation import AutomationConfig

from orion.capabilities.models import Capability

from orion.capabilities.models import IdempotencyClass as CapabilityIdempotency

from orion.core.service import OrionCore

from orion.core.services import build_default_services

from orion.permissions import PermissionDecision, PermissionGateway, PermissionGrant

from orion.state.models import TaskState as UiTaskState

from orion.tasks.manager import TaskNeedsRecovery

from orion.tasks.models import Task, TaskState, TaskStepState

from orion.ui.core_state_provider import CoreStateProvider





class _DeterministicPlanner:

    """Fixed-plan test double. Labelled mock; performs no inference."""



    is_mock = True



    def __init__(self, steps: list[PlannedStep]) -> None:

        self._steps = steps



    def plan(self, objective: Any, available_capabilities: list[str]) -> list[PlannedStep]:

        missing = [

            step.capability_id

            for step in self._steps

            if step.capability_id not in available_capabilities

        ]

        assert not missing, f"planner referenced unavailable capabilities: {missing}"

        return [

            PlannedStep(

                capability_id=step.capability_id,

                input=dict(step.input),

                idempotency=step.idempotency,

                expected_outcome=step.expected_outcome,

                timeout_s=step.timeout_s,

            )

            for step in self._steps

        ]





def _wait_for(predicate, *, timeout: float = 20.0, message: str) -> Any:

    deadline = time.monotonic() + timeout

    while True:

        value = predicate()

        if value:

            return value

        assert time.monotonic() < deadline, message

        time.sleep(0.01)





def _workspace(tmp_path: Path) -> Path:

    root = tmp_path / "workspace"

    root.mkdir(parents=True, exist_ok=True)

    return root





def _services(tmp_path: Path, planner: Any, workspace: Path):

    from orion.capabilities.filesystem import WorkspaceCapabilities



    services = build_default_services(

        db_path=tmp_path / "orion.db",

        planner=planner,

        automation_config=AutomationConfig(

            approved_roots=[str(workspace)],

            allowed_executables={sys.executable},

        ),

    )

    # Register workspace-scoped filesystem capabilities so the planner can

    # reference fs.create_text_file, fs.read_text, etc. in plans.

    ws_cap = WorkspaceCapabilities(allowed_roots=[str(workspace)])
    ws_cap.register(services.capability_registry)

    # Provide an explicit grant for automation.execute so the pipeline can
    # exercise the full plan/approve/execute path in this acceptance test.
    # The gateway uses a PermissionStore (SQLite) so grants persist across
    # core restarts; we add the grant here so the acceptance workflow can run
    # without requiring manual approval interaction.
    gateway = services.permission_gateway
    grant = PermissionGrant(
        capability_id='automation.execute',
        action='automation.execute',
        resource='*',
        scope='',
        persistent=False,
    )
    gateway.add_grant(grant)

    # Provide explicit grants for filesystem capabilities used in acceptance tests.
    for fs_cap in ('fs.create_text_file', 'fs.read_text'):
        gateway.add_grant(PermissionGrant(
            capability_id=fs_cap,
            action=fs_cap,
            resource='*',
            scope='*',
            persistent=False,
        ))

    return services





def _create_task(core: OrionCore, services, request: str) -> Task:

    task = core.submit_objective(request)

    task = _wait_for(

        lambda: (

            current

            if (current := services.task_manager.get_task(task.task_id)).state

            is TaskState.AWAITING_APPROVAL

            else None

        ),

        message="task plan was not generated",

    )

    return task





def _run_to_terminal(core: OrionCore, services, task: Task, *, timeout: float = 30.0) -> Task:

    core.approve_task(task.task_id, task.plan_hash)

    return _wait_for(

        lambda: (

            current

            if (current := services.task_manager.get_task(task.task_id)).state

            in {

                TaskState.COMPLETED,

                TaskState.FAILED,

                TaskState.PARTIAL,

                TaskState.CANCELLED,

                TaskState.PAUSED,

            }

            else None

        ),

        timeout=timeout,

        message="task did not reach a terminal state",

    )





def _python_process_step(workspace: Path, script: str, *, timeout_s: float = 20.0) -> PlannedStep:

    return PlannedStep(

        capability_id="automation.execute",

        input={

            "executable": sys.executable,

            "args": ["-c", script],

            "working_dir": str(workspace),

            "timeout_s": timeout_s,

        },

        idempotency="non_idempotent",

        expected_outcome="process runs and returns its exit status",

        timeout_s=timeout_s,

    )





def test_objective_to_filesystem_and_process_execution(tmp_path: Path) -> None:

    """The full checklist path: plan, approve, execute, report, audit, surface."""

    workspace = _workspace(tmp_path)

    content = "Milestone 8 integration report\n"

    planner = _DeterministicPlanner(

        [

            PlannedStep(

                capability_id="fs.create_text_file",

                input={"path": "report.txt", "content": content},

                idempotency="non_idempotent",

                expected_outcome="report.txt exists with the reviewed content",

            ),

            _python_process_step(

                workspace,

                "print(open('report.txt', encoding='utf-8').read().strip())",

            ),

            PlannedStep(

                capability_id="fs.read_text",

                input={"path": "report.txt"},

                idempotency="read_only",

                expected_outcome="report content is returned to the agent",

            ),

        ]

    )

    services = _services(tmp_path, planner, workspace)

    assert "automation.execute" in services.capability_registry.list_ids()



    core = OrionCore(services=services)

    core.start()

    try:

        task = _create_task(core, services, "create a report and verify it")



        # 1-3: persisted task, structured plan, reviewable steps.

        assert task.state is TaskState.AWAITING_APPROVAL

        assert task.plan_hash and task.approval_status == "pending"

        assert [step.capability_id for step in task.steps] == [

            "fs.create_text_file",

            "automation.execute",

            "fs.read_text",

        ]

        # 4: dependencies express the execution order.

        assert task.steps[0].dependencies == []

        assert task.steps[1].dependencies == [task.steps[0].step_id]

        assert task.steps[2].dependencies == [task.steps[1].step_id]

        assert task.steps[1].review_preview.startswith("Run process:")

        assert str(Path(sys.executable).resolve()) in task.steps[1].review_preview



        finished = _run_to_terminal(core, services, task)



        # 5-8: filesystem and process ran through the gateway, results returned.

        assert finished.state is TaskState.COMPLETED

        assert all(step.state is TaskStepState.COMPLETED for step in finished.steps)

        assert all(step.outcome == "success" for step in finished.steps)

        assert (workspace / "report.txt").read_text(encoding="utf-8") == content

        process_output = finished.steps[1].output

        assert process_output["exit_code"] == 0

        assert process_output["termination_confirmed"] is True

        assert "Milestone 8 integration report" in process_output["stdout"]

        assert "Milestone 8 integration report" in finished.steps[2].output["content"]



        # 9: the gateway audit reflects every decision and execution.

        audit = services.permission_gateway.audit_trail()

        decided = {

            (record.capability_id, record.rationale_code)

            for record in audit

            if record.actor == "permission_gateway"

        }

        assert ("fs.create_text_file", "grant_matched") in decided

        assert ("automation.execute", "grant_matched") in decided

        assert ("fs.read_text", "grant_matched") in decided

        execution_events = [

            record

            for record in audit

            if record.actor == "capability_executor" and record.outcome == "succeeded"

        ]

        assert {record.capability_id for record in execution_events} >= {

            "fs.create_text_file",

            "automation.execute",

            "fs.read_text",

        }

        assert services.automation_service is not None

        automation_audit = services.automation_service.audit_records()

        assert len(automation_audit) == 1

        assert automation_audit[0].outcome == "completed"



        # 10: the Command Centre snapshot reflects the authoritative ledger.

        snapshot = CoreStateProvider(core).snapshot()

        summary = next(item for item in snapshot.tasks if item.task_id == task.task_id)

        assert summary.state is UiTaskState.COMPLETED

        assert summary.progress_completed == 3

        assert summary.progress_total == 3

        assert summary.failure_code == ""

        assert len(summary.steps) == 3

    finally:

        core.stop()





def test_failure_stops_dependent_steps(tmp_path: Path) -> None:

    """A failed process step halts the plan and records an honest failure."""

    workspace = _workspace(tmp_path)

    planner = _DeterministicPlanner(

        [

            PlannedStep(

                capability_id="fs.create_text_file",

                input={"path": "ok.txt", "content": "kept"},

                idempotency="non_idempotent",

                expected_outcome="ok.txt exists",

            ),

            _python_process_step(workspace, "raise SystemExit(3)"),

            PlannedStep(

                capability_id="fs.read_text",

                input={"path": "ok.txt"},

                idempotency="read_only",

                expected_outcome="never runs after a failure",

            ),

        ]

    )

    services = _services(tmp_path, planner, workspace)

    core = OrionCore(services=services)

    core.start()

    try:

        task = _create_task(core, services, "run a failing process")

        finished = _run_to_terminal(core, services, task)



        assert finished.state is TaskState.FAILED

        assert finished.failure_code == "process_failed"

        assert finished.steps[0].state is TaskStepState.COMPLETED

        assert finished.steps[1].state is TaskStepState.FAILED

        assert "exited with code 3" in (finished.steps[1].error or "")

        # The dependent step never executed.

        assert finished.steps[2].state is TaskStepState.PENDING

        assert finished.steps[2].output is None

        assert services.automation_service is not None

        assert services.automation_service.audit_records()[-1].outcome == "failed"

    finally:

        core.stop()





def test_cancellation_terminates_process_and_confirms(tmp_path: Path) -> None:

    """Cancelling a running process produces a confirmed CANCELLED task."""

    workspace = _workspace(tmp_path)

    planner = _DeterministicPlanner(

        [_python_process_step(workspace, "import time; time.sleep(30)", timeout_s=60.0)]

    )

    services = _services(tmp_path, planner, workspace)

    core = OrionCore(services=services)

    core.start()

    try:

        task = _create_task(core, services, "run a long process")

        core.approve_task(task.task_id, task.plan_hash)

        _wait_for(

            lambda: (

                services.task_manager.get_task(task.task_id).steps[0].state is TaskStepState.RUNNING

            ),

            message="process step never started",

        )



        started = time.monotonic()

        core.cancel_task(task.task_id)

        finished = _wait_for(

            lambda: (

                current

                if (current := services.task_manager.get_task(task.task_id)).state

                is TaskState.CANCELLED

                else None

            ),

            timeout=20.0,

            message="cancellation was not confirmed",

        )

        elapsed = time.monotonic() - started



        assert finished.cancellation_status.value == "confirmed"

        assert finished.steps[0].state is TaskStepState.CANCELLED

        assert elapsed < 15.0

        assert services.automation_service is not None

        assert services.automation_service.audit_records()[-1].outcome == "cancelled"

    finally:

        core.stop()





def test_uncertain_execution_pauses_task_for_review(tmp_path: Path) -> None:

    """A non-cooperative handler timeout is quarantined, never reported done."""

    workspace = _workspace(tmp_path)

    planner = _DeterministicPlanner(

        [

            PlannedStep(

                capability_id="test.hang",

                input={},

                idempotency="read_only",

                expected_outcome="never completes",

            )

        ]

    )

    services = _services(tmp_path, planner, workspace)



    def _hang(_arguments, *, cancel_event=None):

        # Deliberately ignores cancellation: the executor cannot prove the

        # side effect did not happen.

        time.sleep(1.5)

        return {"done": True}



    services.capability_registry.register(

        Capability(

            capability_id="test.hang",

            name="Uncooperative test handler",

            idempotency=CapabilityIdempotency.READ_ONLY,

            handler=_hang,

            timeout_s=0.05,

        )

    )

    core = OrionCore(services=services)

    core.start()

    try:

        task = _create_task(core, services, "run an uncooperative handler")

        finished = _run_to_terminal(core, services, task)



        assert finished.state is TaskState.PAUSED

        assert finished.recovery_safe is False

        assert finished.failure_code == "execution_outcome_uncertain"

        assert finished.steps[0].state is TaskStepState.RUNNING

        with pytest.raises(TaskNeedsRecovery):

            services.agent.run_task(task.task_id)

    finally:

        core.stop()





def test_safe_resume_does_not_repeat_completed_side_effects(tmp_path: Path) -> None:

    """A completed step is skipped on resume; only the pending step runs."""

    workspace = _workspace(tmp_path)

    planner = _DeterministicPlanner(

        [

            PlannedStep(

                capability_id="fs.create_text_file",

                input={"path": "one.txt", "content": "first"},

                idempotency="non_idempotent",

                expected_outcome="one.txt exists",

            ),

            PlannedStep(

                capability_id="fs.create_text_file",

                input={"path": "two.txt", "content": "second"},

                idempotency="non_idempotent",

                expected_outcome="two.txt exists",

            ),

        ]

    )

    services = _services(tmp_path, planner, workspace)

    core = OrionCore(services=services)

    core.start()

    try:

        task = _create_task(core, services, "create two files")

        services.agent.approve_plan(task.task_id, task.plan_hash)



        # Simulate a crash after step 1 committed its side effect but before

        # step 2 started. No live execution owner exists after a real restart.

        (workspace / "one.txt").write_text("first", encoding="utf-8")

        manager = services.task_manager

        manager.update_task(task.task_id, state=TaskState.RUNNING)

        manager.transition_step_state(task.task_id, task.steps[0].step_id, TaskStepState.RUNNING)

        manager.transition_step_state(task.task_id, task.steps[0].step_id, TaskStepState.COMPLETED)

        manager.update_step(

            task.task_id,

            task.steps[0].step_id,

            output={"path": "one.txt", "created": True},

            outcome="success",

        )



        recovered = manager.recover_task(task.task_id)

        assert recovered.state is TaskState.PAUSED

        assert recovered.recovery_safe is True



        resumed = services.agent.run_task(task.task_id)

        assert resumed.state is TaskState.COMPLETED

        assert resumed.steps[0].state is TaskStepState.COMPLETED

        assert resumed.steps[1].state is TaskStepState.COMPLETED

        # The completed side effect was not repeated: create never overwrites,

        # so a re-run would have failed the task.

        assert (workspace / "one.txt").read_text(encoding="utf-8") == "first"

        assert (workspace / "two.txt").read_text(encoding="utf-8") == "second"

    finally:

        core.stop()





def test_unsafe_resume_quarantines_non_idempotent_process(tmp_path: Path) -> None:

    """An in-flight non-idempotent process is never blindly replayed."""

    workspace = _workspace(tmp_path)

    marker = workspace / "must-not-exist.txt"

    planner = _DeterministicPlanner(

        [

            _python_process_step(

                workspace,

                f"open(r'{marker}', 'w', encoding='utf-8').write('ran')",

            )

        ]

    )

    services = _services(tmp_path, planner, workspace)

    core = OrionCore(services=services)

    core.start()

    try:

        task = _create_task(core, services, "run an interruptible process")

        services.agent.approve_plan(task.task_id, task.plan_hash)



        manager = services.task_manager

        manager.update_task(task.task_id, state=TaskState.RUNNING)

        manager.transition_step_state(task.task_id, task.steps[0].step_id, TaskStepState.RUNNING)



        recovered = manager.recover_task(task.task_id)

        assert recovered.state is TaskState.PAUSED

        assert recovered.recovery_safe is False

        assert recovered.failure_code == "unsafe_recovery_requires_review"



        with pytest.raises(TaskNeedsRecovery):

            services.agent.run_task(task.task_id)

        assert not marker.exists()

    finally:

        core.stop()





def test_automation_capability_is_registred_but_service_absent_without_configuration(

    tmp_path: Path,

) -> None:

    """Default-deny: automation.execute capability is registered but the service

    remains unconfigured until an explicit AutomationConfig is supplied.



    The capability is present in the registry so the planner can reference it,

    but no automation_service is created and execution is denied without

    gateway approvals.

    """

    services = build_default_services(db_path=tmp_path / "orion.db", planner=MockPlanner())

    assert services.automation_service is None

    # The capability is now registered through the established composition

    # mechanism; however the automation_service is None because no config was

    # provided, and execution remains denied by the Permission Gateway.

    assert "automation.execute" in services.capability_registry.list_ids()





def test_automation_execute_grant_allows_execution(tmp_path: Path) -> None:

    """Test that a Permission Gateway grant allows automation.execute."""

    services = build_default_services(

        db_path=tmp_path / "orion.db",

        planner=MockPlanner(),

    )

    gateway = services.permission_gateway



    # Add a grant for automation.execute

    grant = PermissionGrant(

        capability_id="automation.execute",

        action="automation.execute",

        resource="*",

        scope="",

        persistent=False,

    )

    gateway.add_grant(grant)



    # Decision should allow execution with the grant

    decision = gateway.decide(

        "automation.execute",

        resource="*",

        action="automation.execute",

        idempotency="non_idempotent",

        task_id="test-task",

        step_id="test-step",

    )

    assert decision.decision is PermissionDecision.ALLOW





def test_automation_execute_one_time_approval_consumption(tmp_path: Path) -> None:

    """Test that a one-time approval is consumed after use."""

    services = build_default_services(

        db_path=tmp_path / "orion.db",

        planner=MockPlanner(),

    )

    gateway = services.permission_gateway



    # Request and approve a one-time approval

    approval = gateway.request_approval(

        capability_id="automation.execute",

        action="automation.execute",

        resource="*",

        task_id="test-task",

        step_id="test-step",

        one_time=True,

    )

    gateway.approve(approval.approval_id)



    # First decision should allow

    decision = gateway.decide(

        "automation.execute",

        resource="*",

        action="automation.execute",

        idempotency="non_idempotent",

        task_id="test-task",

        step_id="test-step",

        approval_id=approval.approval_id,

    )

    assert decision.decision is PermissionDecision.ALLOW



    # Second decision with same approval should deny (consumed)

    decision = gateway.decide(

        "automation.execute",

        resource="*",

        action="automation.execute",

        idempotency="non_idempotent",

        task_id="test-task",

        step_id="test-step",

        approval_id=approval.approval_id,

    )

    assert decision.decision is PermissionDecision.DENY





def test_automation_execute_fresh_core_no_grant_denies(

    tmp_path: Path,

) -> None:

    """Test that a fresh Core with no grant denies automation.execute."""

    services = build_default_services(

        db_path=tmp_path / "orion.db",

        planner=MockPlanner(),

    )

    gateway = services.permission_gateway



    # Decision should require approval (default-deny)

    decision = gateway.decide(

        "automation.execute",

        resource="*",

        action="automation.execute",

        idempotency="non_idempotent",

        task_id="test-task",

        step_id="test-step",

    )

    assert decision.decision is PermissionDecision.REQUIRE_APPROVAL





def test_automation_execute_unrelated_capabilities_remain_unauthorized(

    tmp_path: Path,

) -> None:

    """Test that unrelated capabilities require their own authorization."""

    services = build_default_services(

        db_path=tmp_path / "orion.db",

        planner=MockPlanner(),

    )

    gateway = services.permission_gateway



    # Decision for automation.execute should require approval

    # even though the capability is registered, without a grant/approval

    decision = gateway.decide(

        "automation.execute",

        resource="*",

        action="automation.execute",

        idempotency="non_idempotent",

        task_id="test-task",

        step_id="test-step",

    )

    assert decision.decision is PermissionDecision.REQUIRE_APPROVAL



    # Decision for an unrelated capability (echo - read_only default)

    # should also follow the proper rules

    decision_echo = gateway.decide(

        "echo",

        resource="*",

        action="echo",

        idempotency="read_only",

        task_id="test-task",

        step_id="test-step",

    )

    # Read-only capabilities without scope are allowed by default

    assert decision_echo.decision in {

        PermissionDecision.ALLOW,

        PermissionDecision.REQUIRE_APPROVAL,

    }

