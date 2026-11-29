"""Task and objective domain models for Orion's resident agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class TaskState(StrEnum):
    CREATED = "created"
    PLANNED = "planned"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARTIAL = "partial"
    REJECTED = "rejected"

    # Aliases used by some callers.
    PENDING = "created"
    DONE = "completed"


class TaskStepState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


class CancellationStatus(StrEnum):
    NONE = "none"
    REQUESTED = "requested"
    CONFIRMED = "confirmed"
    UNCERTAIN = "uncertain"


class IdempotencyClass(StrEnum):
    READ_ONLY = "read_only"
    IDEMPOTENT = "idempotent"
    NON_IDEMPOTENT = "non_idempotent"


class RecoveryDecision(StrEnum):
    SAFE_TO_RESUME = "safe_to_resume"
    REQUIRES_REPLANNING = "requires_replanning"
    REQUIRES_NEW_APPROVAL = "requires_new_approval"
    REQUIRES_HUMAN_INTERVENTION = "requires_human_intervention"
    UNCERTAIN_OUTCOME = "uncertain_outcome"
    TERMINAL_FAILURE = "terminal_failure"


class ObjectiveState(StrEnum):
    RECEIVED = "received"
    PLANNED = "planned"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class Objective:
    objective_id: str = field(default_factory=lambda: str(uuid4()))
    request: str = ""
    state: ObjectiveState = ObjectiveState.RECEIVED
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "objective_id": self.objective_id,
            "request": self.request,
            "state": self.state.value,
            "created_at": self.created_at,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class TaskStep:
    step_id: str = field(default_factory=lambda: str(uuid4()))
    task_id: str = ""
    sequence: int = 0
    capability_id: str = ""
    capability_version: str = "1"
    input: dict[str, Any] = field(default_factory=dict)
    state: TaskStepState = TaskStepState.PENDING
    idempotency: IdempotencyClass = IdempotencyClass.NON_IDEMPOTENT
    permission_decision: str = "not_evaluated"
    started_at: str | None = None
    ended_at: str | None = None
    outcome: str = ""
    output: Any = None
    output_ref: str | None = None
    error: str | None = None
    retry_count: int = 0
    timeout_s: float = 30.0
    expected_outcome: str = ""
    review_preview: str = ""
    dependencies: list[str] = field(default_factory=list)
    risk: str = "low"
    approval_required: bool = False
    permission_approval_ids: list[str] = field(default_factory=list)
    # Recovery assessment fields
    recovery_decision: RecoveryDecision = RecoveryDecision.UNCERTAIN_OUTCOME
    side_effects_uncertain: bool = False
    completed_steps_persisted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "task_id": self.task_id,
            "sequence": self.sequence,
            "capability_id": self.capability_id,
            "capability_version": self.capability_version,
            "input": dict(self.input),
            "state": self.state.value,
            "idempotency": self.idempotency.value,
            "permission_decision": self.permission_decision,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "outcome": self.outcome,
            "output": self.output,
            "output_ref": self.output_ref,
            "error": self.error,
            "retry_count": self.retry_count,
            "timeout_s": self.timeout_s,
            "expected_outcome": self.expected_outcome,
            "review_preview": self.review_preview,
            "dependencies": list(self.dependencies),
            "risk": self.risk,
            "approval_required": self.approval_required,
            "permission_approval_ids": list(self.permission_approval_ids),
            "recovery_decision": self.recovery_decision.value,
            "side_effects_uncertain": self.side_effects_uncertain,
            "completed_steps_persisted": self.completed_steps_persisted,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskStep:
        return cls(
            step_id=data["step_id"],
            task_id=data.get("task_id", ""),
            sequence=data.get("sequence", 0),
            capability_id=data.get("capability_id", ""),
            capability_version=data.get("capability_version", "1"),
            input=dict(data.get("input", {}) or {}),
            state=TaskStepState(data.get("state", TaskStepState.PENDING.value)),
            idempotency=IdempotencyClass(
                data.get("idempotency", IdempotencyClass.NON_IDEMPOTENT.value)
            ),
            permission_decision=data.get("permission_decision", "not_evaluated"),
            started_at=data.get("started_at"),
            ended_at=data.get("ended_at"),
            outcome=data.get("outcome", ""),
            output=data.get("output"),
            output_ref=data.get("output_ref"),
            error=data.get("error"),
            retry_count=data.get("retry_count", 0),
            timeout_s=data.get("timeout_s", 30.0),
            expected_outcome=str(data.get("expected_outcome", "")),
            review_preview=str(data.get("review_preview", "")),
            dependencies=list(data.get("dependencies", [])),
            risk=str(data.get("risk", "low")),
            approval_required=bool(data.get("approval_required", False)),
            permission_approval_ids=list(data.get("permission_approval_ids", [])),
            recovery_decision=RecoveryDecision(
                data.get("recovery_decision", RecoveryDecision.UNCERTAIN_OUTCOME.value)
            ),
            side_effects_uncertain=bool(data.get("side_effects_uncertain", False)),
            completed_steps_persisted=bool(data.get("completed_steps_persisted", False)),
        )


@dataclass(slots=True)
class Task:
    task_id: str = field(default_factory=lambda: str(uuid4()))
    objective_id: str = ""
    title: str = ""
    state: TaskState = TaskState.CREATED
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    started_at: str | None = None
    finished_at: str | None = None
    steps: list[TaskStep] = field(default_factory=list)
    current_step: int = 0
    checkpoint: str = ""
    result_summary: str = ""
    failure_code: str | None = None
    request_id: str | None = None
    recovery_safe: bool = True
    request: str = ""
    cancellation_status: CancellationStatus = CancellationStatus.NONE
    plan_hash: str = ""
    approved_plan_hash: str = ""
    approval_status: str = "not_requested"
    # Recovery assessment fields
    recovery_decision: RecoveryDecision = RecoveryDecision.UNCERTAIN_OUTCOME
    last_recovery_at: str | None = None
    recovery_reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "objective_id": self.objective_id,
            "title": self.title,
            "state": self.state.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "steps": [s.as_dict() for s in self.steps],
            "current_step": self.current_step,
            "checkpoint": self.checkpoint,
            "result_summary": self.result_summary,
            "failure_code": self.failure_code,
            "request_id": self.request_id,
            "recovery_safe": self.recovery_safe,
            "request": self.request,
            "cancellation_status": self.cancellation_status.value,
            "plan_hash": self.plan_hash,
            "approved_plan_hash": self.approved_plan_hash,
            "approval_status": self.approval_status,
            "recovery_decision": self.recovery_decision.value,
            "last_recovery_at": self.last_recovery_at,
            "recovery_reason": self.recovery_reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Task:
        return cls(
            task_id=data["task_id"],
            objective_id=data.get("objective_id", ""),
            title=data.get("title", ""),
            state=TaskState(data.get("state", TaskState.CREATED.value)),
            created_at=data.get("created_at", ""),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            steps=[TaskStep.from_dict(s) for s in data.get("steps", [])],
            current_step=data.get("current_step", 0),
            checkpoint=data.get("checkpoint", ""),
            result_summary=data.get("result_summary", ""),
            failure_code=data.get("failure_code"),
            request_id=data.get("request_id"),
            recovery_safe=data.get("recovery_safe", True),
            request=data.get("request", ""),
            cancellation_status=CancellationStatus(
                data.get("cancellation_status", CancellationStatus.NONE.value)
            ),
            plan_hash=str(data.get("plan_hash", "")),
            approved_plan_hash=str(data.get("approved_plan_hash", "")),
            approval_status=str(data.get("approval_status", "not_requested")),
            recovery_decision=RecoveryDecision(
                data.get("recovery_decision", RecoveryDecision.UNCERTAIN_OUTCOME.value)
            ),
            last_recovery_at=data.get("last_recovery_at"),
            recovery_reason=data.get("recovery_reason", ""),
        )
