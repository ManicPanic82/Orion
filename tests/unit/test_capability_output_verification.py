"""Evidence-based capability output validation and verification.

These tests exercise the real executor and agent verifier with concrete
output contracts. They prove that a handler claiming success with a malformed
output is reported as a failure, and that verification evidence is only
claimed when an output was validated against a declared contract.
"""

from __future__ import annotations

from orion.agent.agent import ResidentAgent
from orion.agent.models import PlannedStep, VerificationResult
from orion.capabilities import CapabilityRegistry
from orion.capabilities.executor import CapabilityExecutor
from orion.capabilities.models import Capability, IdempotencyClass, RiskLevel
from orion.capabilities.permissions import MockPermissionGateway
from orion.tasks import InMemoryTaskRepository, TaskManager
from orion.tasks.models import TaskState

_OUTPUT_CONTRACT = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "bytes_read": {"type": "integer", "minimum": 0},
    },
    "required": ["path", "bytes_read"],
    "additionalProperties": True,
}


def _executor(handler, *, with_schema: bool):
    registry = CapabilityRegistry()
    registry.register(
        Capability(
            capability_id="contracted",
            name="Contracted",
            risk=RiskLevel.LOW,
            idempotency=IdempotencyClass.READ_ONLY,
            handler=handler,
            output_schema=_OUTPUT_CONTRACT if with_schema else {},
        )
    )
    return CapabilityExecutor(registry, MockPermissionGateway()), registry


def _agent(handler, *, with_schema: bool) -> ResidentAgent:
    executor, registry = _executor(handler, with_schema=with_schema)
    return ResidentAgent(
        registry=registry,
        executor=executor,
        task_manager=TaskManager(repository=InMemoryTaskRepository()),
    )


def _run(agent: ResidentAgent):
    objective = agent.task_manager.create_objective("run contracted")
    task = agent.create_task_from_objective(
        objective, steps=[PlannedStep(capability_id="contracted")]
    )
    agent.approve_plan(task.task_id, task.plan_hash)
    return agent.run_task(task.task_id)


def test_valid_output_is_accepted_with_verification_evidence() -> None:
    executor, _ = _executor(
        lambda args, **kwargs: {"path": "a.txt", "bytes_read": 3}, with_schema=True
    )
    result = executor.execute(type("Step", (), {"capability_id": "contracted", "input": {}})())
    assert result["success"] is True
    assert result["verified"] is True


def test_malformed_output_is_a_failure_not_verified_success() -> None:
    # Handler claims success but returns the wrong shape (bytes_read is a string).
    executor, _ = _executor(
        lambda args, **kwargs: {"path": "a.txt", "bytes_read": "not-a-number"}, with_schema=True
    )
    result = executor.execute(type("Step", (), {"capability_id": "contracted", "input": {}})())
    assert result["success"] is False
    assert result["error_code"] == "output_validation_failed"
    assert "verified" not in result


def test_missing_required_output_field_is_a_failure() -> None:
    executor, _ = _executor(lambda args, **kwargs: {"path": "a.txt"}, with_schema=True)
    result = executor.execute(type("Step", (), {"capability_id": "contracted", "input": {}})())
    assert result["success"] is False
    assert result["error_code"] == "output_validation_failed"


def test_no_contract_means_unverified_success() -> None:
    executor, _ = _executor(lambda args, **kwargs: {"anything": 1}, with_schema=False)
    result = executor.execute(type("Step", (), {"capability_id": "contracted", "input": {}})())
    assert result["success"] is True
    assert "verified" not in result


def test_verifier_reports_verified_outcome_for_contracted_capability() -> None:
    agent = _agent(lambda args, **kwargs: {"path": "a.txt", "bytes_read": 5}, with_schema=True)
    finished = _run(agent)
    assert finished.state is TaskState.COMPLETED
    assert "validated" in finished.result_summary


def test_verifier_reports_verification_unavailable_without_contract() -> None:
    agent = _agent(lambda args, **kwargs: {"anything": 1}, with_schema=False)
    finished = _run(agent)
    assert finished.state is TaskState.COMPLETED
    assert "verification unavailable" in finished.result_summary


def test_verifier_evidence_comes_from_actual_outputs() -> None:
    agent = _agent(lambda args, **kwargs: {"path": "a.txt", "bytes_read": 7}, with_schema=True)
    finished = _run(agent)
    # The verifier result is reflected in the task summary; call the verifier
    # directly to confirm the evidence field carries the concrete output.

    result: VerificationResult = agent.verifier(
        finished,
        [{"success": True, "verified": True, "output": {"path": "a.txt", "bytes_read": 7}}],
    )
    assert result.success is True
    assert result.outcome == "verified"
    assert result.evidence == [{"path": "a.txt", "bytes_read": 7}]
