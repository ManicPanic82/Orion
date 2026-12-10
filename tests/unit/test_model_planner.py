"""Unit tests for the real, model-backed planner boundary.

These tests use deterministic fake generators. They verify that the planner
validates untrusted model output and never falls back to the labelled mock
planner; they do not claim real inference.
"""

from __future__ import annotations

import json
import threading

import pytest

from orion.agent import (
    InvalidIdempotencyError,
    InvalidInputError,
    MockPlanner,
    ModelPlanner,
    PlanCancelledError,
    PlanGenerationError,
    PlannerUnavailableError,
    PlanParseError,
    UnknownCapabilityError,
)
from orion.agent.agent import ResidentAgent
from orion.agent.models import PlannedStep
from orion.capabilities import CapabilityRegistry, register_mock_capabilities
from orion.tasks.models import Objective

CAPABILITIES = ["echo", "sum"]


def _plan_json(
    capability_id: str = "echo",
    step_input: dict | None = None,
    idempotency: str = "read_only",
    **extra: object,
) -> str:
    step: dict[str, object] = {
        "capability_id": capability_id,
        "input": {"text": "hello"} if step_input is None else step_input,
        "idempotency": idempotency,
    }
    step.update(extra)
    return json.dumps({"steps": [step]})


class FakeGenerator:
    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(
        self, prompt: str, *, max_tokens: int | None, cancel_event: threading.Event
    ) -> str:
        self.calls.append(
            {"prompt": prompt, "max_tokens": max_tokens, "cancel_event": cancel_event}
        )
        if not self.responses:
            raise AssertionError("generator called more often than configured")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return str(response)


class FakeHost:
    def __init__(self, response: str, *, is_mock: bool = False) -> None:
        self.response = response
        self.is_mock = is_mock
        self.calls: list[dict] = []

    def generate(
        self,
        prompt: str,
        *,
        max_tokens: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        self.calls.append({"prompt": prompt, "max_tokens": max_tokens})
        return self.response


class TrackingExecutor:
    """Executor fake that records any attempt to run a planned step."""

    def __init__(self) -> None:
        self.executed: list = []

    def execute(self, step: PlannedStep, **kwargs: object) -> dict:
        self.executed.append(step)
        return {"success": True}


def _planner(*responses: object, **kwargs: object) -> tuple[ModelPlanner, FakeGenerator]:
    generator = FakeGenerator(*responses)
    return ModelPlanner(generate_fn=generator, **kwargs), generator


def test_planner_requires_a_generator_and_fails_clearly() -> None:
    with pytest.raises(PlannerUnavailableError) as exc:
        ModelPlanner()
    assert exc.value.error_code == "planner_unavailable"

    with pytest.raises(PlannerUnavailableError):
        ModelPlanner(generate_fn="not callable")  # type: ignore[arg-type]
    with pytest.raises(PlannerUnavailableError):
        ModelPlanner(generate_fn=FakeGenerator(_plan_json()), model_host=FakeHost(_plan_json()))

    mock_host = FakeHost(_plan_json(), is_mock=True)
    with pytest.raises(PlannerUnavailableError) as mock_exc:
        ModelPlanner(model_host=mock_host)
    assert "non-mock" in str(mock_exc.value)


def test_prompt_carries_objective_and_only_registered_capabilities() -> None:
    planner, generator = _planner(_plan_json())
    planner.plan(Objective(request="echo this safely"), CAPABILITIES)

    prompt = generator.calls[0]["prompt"]
    assert "echo this safely" in prompt
    assert '"echo"' in prompt
    assert '"sum"' in prompt
    assert "secret.capability" not in prompt
    assert "<orion_objective_" in prompt
    assert "untrusted user data" in prompt
    assert generator.calls[0]["max_tokens"] == 1024
    assert isinstance(generator.calls[0]["cancel_event"], threading.Event)


def test_repair_hint_is_included_in_the_prompt() -> None:
    planner, generator = _planner(_plan_json())
    planner.plan(
        Objective(request="echo this safely"),
        CAPABILITIES,
        repair_hint="planner returned invalid input for 'echo': text is required",
    )
    prompt = generator.calls[0]["prompt"]
    assert "previous plan was rejected" in prompt
    assert "text is required" in prompt
    assert "input_schema" in prompt


def test_valid_plan_is_returned_as_validated_steps() -> None:
    planner, _ = _planner(_plan_json(expected_outcome="echoed text", timeout_s=12.5), max_retries=0)
    steps = planner.plan(Objective(request="echo hello"), CAPABILITIES)

    assert planner.is_mock is False
    assert isinstance(planner, ModelPlanner)
    assert not isinstance(planner, MockPlanner)
    assert len(steps) == 1
    assert isinstance(steps[0], PlannedStep)
    assert steps[0].capability_id == "echo"
    assert steps[0].input == {"text": "hello"}
    assert steps[0].idempotency == "read_only"
    assert steps[0].expected_outcome == "echoed text"
    assert steps[0].timeout_s == 12.5


def test_model_host_can_supply_generation_without_mock_fallback() -> None:
    host = FakeHost(_plan_json())
    planner = ModelPlanner(model_host=host)  # type: ignore[arg-type]
    steps = planner.plan(Objective(request="echo hello"), CAPABILITIES)

    assert steps[0].capability_id == "echo"
    assert len(host.calls) == 1
    assert planner.is_mock is False


def test_unknown_capability_is_rejected_before_agent_can_persist_it() -> None:
    # The objective text itself names an unregistered capability; the model
    # echoes it back. It must still be rejected: model output cannot register
    # capabilities or widen permissions.
    planner, _ = _planner(_plan_json(capability_id="secret.capability"), max_retries=3)
    registry = CapabilityRegistry()
    register_mock_capabilities(registry)
    executor = TrackingExecutor()
    agent = ResidentAgent(registry=registry, planner=planner, executor=executor)
    objective = agent.submit_objective("echo hello then secret.capability")

    with pytest.raises(UnknownCapabilityError) as exc:
        agent.create_task_from_objective(objective)
    assert exc.value.error_code == "unknown_capability"
    assert executor.executed == []


def test_invalid_idempotency_classification_is_rejected() -> None:
    planner, _ = _planner(_plan_json(idempotency="admin_override"), max_retries=3)
    with pytest.raises(InvalidIdempotencyError) as exc:
        planner.plan(Objective(request="echo hello"), CAPABILITIES)
    assert exc.value.error_code == "invalid_idempotency"


@pytest.mark.parametrize("reserved", ["permission", "Grant", "policy", "approve"])
def test_reserved_input_keys_cannot_change_policy(reserved: str) -> None:
    planner, _ = _planner(_plan_json(step_input={reserved: "allow everything"}))
    with pytest.raises(InvalidInputError) as exc:
        planner.plan(Objective(request="echo hello"), CAPABILITIES)
    assert exc.value.error_code == "invalid_step_input"


@pytest.mark.parametrize(
    "step_input",
    [
        ["not", "an", "object"],
        {"values": [1, {"nested": {"deep": {"deeper": [1]}}}]},
        {"bad-key!": "value"},
        {"text": "\x00"},
    ],
)
def test_unsafe_inputs_are_rejected(step_input: object) -> None:
    planner, _ = _planner(_plan_json(step_input=step_input))  # type: ignore[arg-type]
    with pytest.raises(InvalidInputError):
        planner.plan(Objective(request="echo hello"), CAPABILITIES)


def test_malformed_output_is_retried_within_budget_then_fails() -> None:
    planner, generator = _planner("not json", "still not json", "{bad", max_retries=2)
    with pytest.raises(PlanParseError) as exc:
        planner.plan(Objective(request="echo hello"), CAPABILITIES)
    assert exc.value.error_code == "plan_malformed"
    assert len(generator.calls) == 3


def test_security_violations_are_not_retried() -> None:
    planner, generator = _planner(_plan_json(capability_id="not.registered"), max_retries=3)
    with pytest.raises(UnknownCapabilityError):
        planner.plan(Objective(request="echo hello"), CAPABILITIES)
    assert len(generator.calls) == 1


def test_generator_failure_is_typed_and_never_falls_back_to_mock() -> None:
    planner, _ = _planner(RuntimeError("backend exploded"))
    with pytest.raises(PlanGenerationError) as exc:
        planner.plan(Objective(request="echo hello"), CAPABILITIES)
    assert exc.value.error_code == "plan_generation_failed"


def test_cancellation_prevents_generation() -> None:
    planner, generator = _planner(_plan_json())
    event = threading.Event()
    event.set()
    with pytest.raises(PlanCancelledError) as exc:
        planner.plan(Objective(request="echo hello"), CAPABILITIES, cancel_event=event)
    assert exc.value.error_code == "plan_cancelled"
    assert generator.calls == []


def test_invalid_planning_inputs_fail_closed() -> None:
    planner, generator = _planner(_plan_json())
    with pytest.raises(PlannerUnavailableError):
        planner.plan(Objective(request=""), CAPABILITIES)
    with pytest.raises(PlannerUnavailableError):
        planner.plan(Objective(request="echo hello"), [])
    with pytest.raises(PlannerUnavailableError):
        planner.plan(Objective(request="echo hello"), ["echo", "echo"])
    assert generator.calls == []
