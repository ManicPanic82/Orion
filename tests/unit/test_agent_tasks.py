"""Tests for resident agent task execution."""

from __future__ import annotations

import threading

import pytest

from orion.agent import ResidentAgent
from orion.capabilities import CapabilityRegistry, register_mock_capabilities
from orion.capabilities.executor import CapabilityExecutor
from orion.capabilities.models import Capability, RiskLevel
from orion.capabilities.models import IdempotencyClass as CapabilityIdempotency
from orion.capabilities.permissions import MockPermissionGateway
from orion.tasks import InMemoryTaskRepository, TaskManager
from orion.tasks.manager import TaskAlreadyRunning, TaskIsTerminal, TaskNeedsRecovery
from orion.tasks.models import CancellationStatus, TaskState


def _make_agent() -> ResidentAgent:
    reg = CapabilityRegistry()
    register_mock_capabilities(reg)
    executor = CapabilityExecutor(reg, MockPermissionGateway())
    return ResidentAgent(
        registry=reg,
        executor=executor,
        task_manager=TaskManager(repository=InMemoryTaskRepository()),
    )


def test_default_planner_is_real_and_not_mock() -> None:
    from orion.agent.planner import RulesPlanner

    agent = ResidentAgent()

    assert isinstance(agent.planner, RulesPlanner)
    assert agent.planner.is_mock is False


def _approve(agent: ResidentAgent, task):
    """Explicitly review the persisted plan in execution-focused tests."""
    current = agent.task_manager.get_task(task.task_id)
    if current.state is TaskState.CREATED:
        agent.task_manager.begin_proposal(task.task_id)
        steps = agent._build_task_steps(
            [
                type(
                    "Planned",
                    (),
                    {
                        "capability_id": s.capability_id,
                        "input": s.input,
                        "idempotency": s.idempotency.value,
                        "timeout_s": s.timeout_s,
                        "expected_outcome": s.expected_outcome or "test outcome",
                    },
                )
                for s in current.steps
            ]
        )
        digest = agent.plan_digest(current.request or current.title, steps, agent.registry)
        current = agent.task_manager.set_plan(task.task_id, steps, plan_hash=digest)
        agent.task_manager.release_execution(task.task_id)
    if current.state is TaskState.AWAITING_APPROVAL:
        agent.approve_plan(task.task_id, current.plan_hash)
    return agent.task_manager.get_task(task.task_id)


def test_objective_creates_task() -> None:
    agent = _make_agent()
    task = agent.submit_and_create_task("echo hello")
    assert task.task_id
    assert len(task.steps) >= 1
    assert task.state is TaskState.AWAITING_APPROVAL


def test_mock_multi_step_task_runs_and_reports_progress() -> None:
    agent = _make_agent()
    task = agent.submit_and_create_task("echo and sum")
    _approve(agent, task)
    # Force two steps by appending? Use plan output already; mock planner only echo for "echo"
    finished = agent.run_task(task.task_id)
    assert finished.state.value in {"completed", "partial", "failed"}
    assert finished.steps[0].state.value in {"completed", "failed", "cancelled"}


def test_cancellation_stops_pending_work() -> None:
    agent = _make_agent()
    from orion.agent.models import PlannedStep

    objective = agent.task_manager.create_objective("slow operation")
    task = agent.create_task_from_objective(
        objective, steps=[PlannedStep(capability_id="slow", idempotency="read_only")]
    )
    agent.cancel_task(task.task_id)
    with pytest.raises(TaskIsTerminal):
        agent.run_task(task.task_id)
    finished = agent.task_manager.get_task(task.task_id)
    assert finished.state is TaskState.CANCELLED
    assert finished.cancellation_status is CancellationStatus.CONFIRMED


def _agent_with_handler(handler, *, timeout: float = 5.0) -> ResidentAgent:
    registry = CapabilityRegistry()
    registry.register(
        Capability(
            capability_id="wait",
            name="Wait",
            description="Test handler",
            risk=RiskLevel.LOW,
            idempotency=CapabilityIdempotency.READ_ONLY,
            handler=handler,
            timeout_s=timeout,
        )
    )
    manager = TaskManager(repository=InMemoryTaskRepository())
    return ResidentAgent(
        registry=registry,
        executor=CapabilityExecutor(registry, MockPermissionGateway()),
        task_manager=manager,
    )


def test_duplicate_concurrent_run_has_single_handler_owner() -> None:
    entered = threading.Event()
    release = threading.Event()
    calls = 0
    lock = threading.Lock()

    def handler(_args, *, cancel_event=None):
        nonlocal calls
        with lock:
            calls += 1
        entered.set()
        release.wait(2)
        return "done"

    agent = _agent_with_handler(handler)
    from orion.tasks.models import IdempotencyClass, TaskStep

    task = agent.task_manager.create_task(
        agent.task_manager.create_objective("wait"),
        steps=[TaskStep(capability_id="wait", idempotency=IdempotencyClass.READ_ONLY)],
    )
    _approve(agent, task)
    owner = threading.Thread(target=lambda: agent.run_task(task.task_id))
    owner.start()
    assert entered.wait(1)
    with pytest.raises(TaskAlreadyRunning):
        agent.run_task(task.task_id)
    with pytest.raises(TaskAlreadyRunning):
        agent.task_manager.recover_task(task.task_id)
    release.set()
    owner.join(2)
    assert not owner.is_alive()
    assert calls == 1


def test_cancel_waits_for_noncooperative_handler_then_confirms() -> None:
    entered = threading.Event()
    release = threading.Event()

    def handler(_args, *, cancel_event=None):
        entered.set()
        release.wait(2)
        return "side effect finished"

    agent = _agent_with_handler(handler)
    from orion.tasks.models import IdempotencyClass, TaskStep

    task = agent.task_manager.create_task(
        agent.task_manager.create_objective("wait"),
        steps=[TaskStep(capability_id="wait", idempotency=IdempotencyClass.READ_ONLY)],
    )
    _approve(agent, task)
    owner = threading.Thread(target=lambda: agent.run_task(task.task_id))
    owner.start()
    assert entered.wait(1)
    requested = agent.cancel_task(task.task_id)
    assert requested.state is TaskState.RUNNING
    assert requested.cancellation_status is CancellationStatus.REQUESTED
    release.set()
    owner.join(2)
    final = agent.task_manager.get_task(task.task_id)
    assert not owner.is_alive()
    assert final.state is TaskState.CANCELLED
    assert final.cancellation_status is CancellationStatus.CONFIRMED
    assert final.steps[0].outcome == "cancelled"


def test_executor_timeout_quarantines_uncertain_handler() -> None:
    entered = threading.Event()
    release = threading.Event()

    def handler(_args, *, cancel_event=None):
        entered.set()
        release.wait(2)
        return "late side effect"

    agent = _agent_with_handler(handler, timeout=0.05)
    from orion.tasks.models import IdempotencyClass, TaskStep

    task = agent.task_manager.create_task(
        agent.task_manager.create_objective("wait"),
        steps=[TaskStep(capability_id="wait", idempotency=IdempotencyClass.READ_ONLY)],
    )
    _approve(agent, task)
    outcome: list = []
    owner = threading.Thread(target=lambda: outcome.append(agent.run_task(task.task_id)))
    owner.start()
    assert entered.wait(1)
    requested = agent.cancel_task(task.task_id)
    assert requested.cancellation_status is CancellationStatus.REQUESTED
    owner.join(1)
    assert not owner.is_alive()
    task_outcome = outcome[0]
    assert task_outcome.state is TaskState.PAUSED
    assert task_outcome.recovery_safe is False
    assert task_outcome.failure_code == "execution_outcome_uncertain"
    assert task_outcome.cancellation_status is CancellationStatus.UNCERTAIN
    assert task_outcome.steps[0].state.value == "running"
    with pytest.raises(TaskNeedsRecovery):
        agent.run_task(task.task_id)
    release.set()


def test_independent_tasks_execute_concurrently() -> None:
    barrier = threading.Barrier(2)

    def handler(_args, *, cancel_event=None):
        barrier.wait(timeout=1)
        return "done"

    agent = _agent_with_handler(handler)
    from orion.tasks.models import IdempotencyClass, TaskStep

    tasks = [
        agent.task_manager.create_task(
            agent.task_manager.create_objective(f"wait {index}"),
            steps=[TaskStep(capability_id="wait", idempotency=IdempotencyClass.READ_ONLY)],
        )
        for index in range(2)
    ]
    for task in tasks:
        _approve(agent, task)
    threads = [threading.Thread(target=agent.run_task, args=(task.task_id,)) for task in tasks]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2)
    assert all(not thread.is_alive() for thread in threads)
    assert all(
        agent.task_manager.get_task(task.task_id).state is TaskState.COMPLETED for task in tasks
    )


def test_failure_represented() -> None:
    agent = _make_agent()
    from orion.agent.models import PlannedStep

    objective = agent.task_manager.create_objective("this should fail")
    task = agent.create_task_from_objective(
        objective, steps=[PlannedStep(capability_id="fail", idempotency="read_only")]
    )
    agent.approve_plan(task.task_id, task.plan_hash)
    finished = agent.run_task(task.task_id)
    assert finished.state.value in {"failed", "partial"}
    assert finished.steps[0].state.value == "failed"


def test_rejected_and_changed_plans_cannot_execute() -> None:
    from orion.tasks.manager import TaskPlanChanged

    agent = _make_agent()
    task = agent.submit_and_create_task("echo review")
    agent.reject_plan(task.task_id)
    with pytest.raises(TaskIsTerminal):
        agent.run_task(task.task_id)

    changed = agent.submit_and_create_task("echo review again")
    changed.steps[0].input["text"] = "tampered"
    agent.task_manager._repository.save(changed)
    with pytest.raises(TaskPlanChanged):
        agent.approve_plan(changed.task_id, changed.plan_hash)


def test_user_plan_approval_creates_exact_one_time_gateway_approval() -> None:
    from orion.agent.models import PlannedStep
    from orion.permissions import PermissionGateway

    registry = CapabilityRegistry()
    register_mock_capabilities(registry)
    gateway = PermissionGateway()
    manager = TaskManager(repository=InMemoryTaskRepository())
    agent = ResidentAgent(
        registry=registry,
        executor=CapabilityExecutor(registry, gateway),
        task_manager=manager,
    )
    task = agent.create_task_from_objective(
        manager.create_objective("write mock data"),
        steps=[
            PlannedStep(
                capability_id="write_file",
                input={"path": "mock://reviewed", "content": "sample"},
                idempotency="non_idempotent",
            )
        ],
    )
    approved = agent.approve_plan(task.task_id, task.plan_hash)
    approval = gateway.get_approval(approved.steps[0].permission_approval_ids[0])
    assert approval.status.value == "approved"
    assert approval.task_id == task.task_id
    assert approval.step_id == task.steps[0].step_id
    assert approval.resource == "mock:/reviewed"
    assert approval.persistent is False
    assert approval.one_time is True
    finished = agent.run_task(task.task_id)
    assert finished.state is TaskState.COMPLETED
    assert gateway.get_approval(approval.approval_id).status.value == "consumed"


def test_unknown_planner_idempotency_is_rejected() -> None:
    # Their clean tip: unknown planner idempotency classifications fail closed.
    from orion.agent.models import PlannedStep

    agent = _make_agent()
    objective = agent.submit_objective("echo a safe message")
    try:
        agent.create_task_from_objective(
            objective,
            steps=[
                PlannedStep(
                    capability_id="echo",
                    input={"text": "hello"},
                    idempotency="future_unknown_value",
                )
            ],
        )
    except ValueError:
        pass
    else:
        raise AssertionError("unknown planner idempotency should be rejected")


def test_propose_claimed_task_repairs_a_rejected_plan_once(monkeypatch) -> None:
    from orion.agent.models import PlannedStep

    agent = _make_agent()
    hints: list[str | None] = []

    class _RepairingPlanner:
        is_mock = False
        is_model_driven = True

        def plan(self, _objective, _available, *, repair_hint=None):
            hints.append(repair_hint)
            return [
                PlannedStep(capability_id="echo", input={"text": "ok"}, idempotency="read_only")
            ]

    agent.planner = _RepairingPlanner()
    real_build = agent._build_task_steps
    calls = {"n": 0}

    def flaky(planned):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("planner returned invalid input for 'echo': text is required")
        return real_build(planned)

    monkeypatch.setattr(agent, "_build_task_steps", flaky)
    task = agent.accept_objective("say ok")

    planned = agent.propose_claimed_task(task.task_id)

    assert hints == [None, "planner returned invalid input for 'echo': text is required"]
    assert calls["n"] == 2
    assert planned.state is TaskState.AWAITING_APPROVAL


def test_plan_repair_is_bounded_to_one_retry(monkeypatch) -> None:
    agent = _make_agent()
    calls = {"n": 0}

    def always_invalid(_planned):
        calls["n"] += 1
        raise ValueError("invalid input")

    monkeypatch.setattr(agent, "_build_task_steps", always_invalid)
    task = agent.accept_objective("say ok")

    failed = agent.propose_claimed_task(task.task_id)

    assert failed.state is TaskState.FAILED
    assert calls["n"] == 2
    assert failed.failure_code == "planning_failed:ValueError"
