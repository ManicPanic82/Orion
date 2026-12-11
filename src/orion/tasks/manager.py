"""Task manager for Orion's resident agent."""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orion.config.paths import app_data_dir
from orion.tasks.models import (
    CancellationStatus,
    IdempotencyClass,
    Objective,
    RecoveryDecision,
    Task,
    TaskState,
    TaskStep,
    TaskStepState,
)


class TaskOperationError(RuntimeError):
    """Base error for an unsafe or conflicting task operation."""


class TaskAlreadyRunning(TaskOperationError):
    """The task already has an execution owner."""


class TaskIsTerminal(TaskOperationError):
    """A terminal task cannot be run again."""


class TaskNeedsRecovery(TaskOperationError):
    """The task has an uncertain outcome and requires explicit recovery."""


class TaskApprovalRequired(TaskOperationError):
    """The task plan has not received explicit approval."""


class TaskPlanChanged(TaskOperationError):
    """The submitted approval refers to a stale or changed plan."""


_TERMINAL_STATES = frozenset(
    {
        TaskState.COMPLETED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.PARTIAL,
        TaskState.REJECTED,
    }
)

#: Non-terminal tasks can still need approval, cancellation or inspection, so
#: they are always part of a snapshot even when outside the recent window.
_ACTIVE_TASK_STATES = frozenset(TaskState) - _TERMINAL_STATES

#: How many recent tasks a snapshot carries. The task ledger is durable and
#: unbounded, and both serialization and the Command Centre's widget list grow
#: linearly (rendering superlinearly) with it. Older history stays available in
#: the task store and through task-specific API operations.
SNAPSHOT_TASK_LIMIT = 50


if TYPE_CHECKING:
    from orion.core.events import EventStream
from orion.tasks.repository import SQLiteTaskRepository, TaskRepository  # noqa: E402
from orion.tasks.state_machine import transition_step, transition_task  # noqa: E402


class TaskManager:
    def __init__(
        self,
        repository: TaskRepository | None = None,
        events: EventStream | None = None,
        db_path: str | Path | None = None,
        autonomy_policy: Any = None,
    ) -> None:
        # Import at call time, not module scope: importing orion.core.events
        # initialises the orion.core package, whose composition root imports the
        # agent, which in turn imports this module. A module-level import makes
        # `from orion.agent import ResidentAgent` fail in a fresh interpreter.
        from orion.core.events import EventStream

        # Durable by default: task history survives process restarts.
        self._repository = repository or SQLiteTaskRepository(
            db_path if db_path is not None else app_data_dir() / "orion.db"
        )
        self._events = events or EventStream()
        # Rebuild deduplication state from durable task history on startup.
        # Otherwise a repeated client request after restart could create a
        # duplicate task even though the original request is already persisted.
        self._request_index: dict[str, str] = {
            task.request_id: task.task_id for task in self._repository.list() if task.request_id
        }
        self._cancellations: dict[str, threading.Event] = {}
        self._active: set[str] = set()
        self._lock = threading.RLock()
        # Enforced at plan time: step budget and the summed step timeouts.
        self._autonomy_policy = autonomy_policy

    @property
    def events(self) -> EventStream:
        return self._events

    @property
    def autonomy_policy(self) -> Any:
        return self._autonomy_policy

    def set_autonomy_policy(self, policy: Any) -> None:
        """Apply a policy change to plan-time limit enforcement."""
        self._autonomy_policy = policy

    def create_objective(
        self, request: str, *, metadata: dict[str, Any] | None = None
    ) -> Objective:
        return Objective(request=request, metadata=dict(metadata or {}))

    def create_task(
        self,
        objective: Objective,
        *,
        title: str = "",
        steps: list[TaskStep] | None = None,
        request_id: str | None = None,
    ) -> Task:
        with self._lock:
            if request_id is not None and request_id in self._request_index:
                return self._repository.get(self._request_index[request_id])

            task = Task(
                objective_id=objective.objective_id,
                title=title or objective.request[:80],
                request_id=request_id,
                request=objective.request,
            )
            for step in steps or []:
                step.task_id = task.task_id
                task.steps.append(step)
            if task.steps:
                task.state = transition_task(task.state, TaskState.PLANNED)
            self._repository.save(task)
            if request_id is not None:
                self._request_index[request_id] = task.task_id
            self._cancellations[task.task_id] = threading.Event()
            self._events.publish(
                "task.created", {"task_id": task.task_id, "objective_id": objective.objective_id}
            )
            return task

    def get_task(self, task_id: str) -> Task:
        return self._repository.get(task_id)

    def list_tasks(self) -> list[Task]:
        return self._repository.list()

    def list_snapshot_tasks(self, limit: int = SNAPSHOT_TASK_LIMIT) -> list[Task]:
        """Recent tasks plus every non-terminal one, oldest first.

        The durable ledger is unbounded, so a snapshot must not read or
        serialize all of it. The repository narrows the read to the window,
        which keeps the parse cost bounded as history grows.
        """
        return self._repository.list_window(limit=limit, active_states=_ACTIVE_TASK_STATES)

    def cancel_task(self, task_id: str) -> Task:
        with self._lock:
            task = self._repository.get(task_id)
            if task.state in _TERMINAL_STATES:
                return task
            event = self._cancellations.setdefault(task_id, threading.Event())
            event.set()
            task.cancellation_status = CancellationStatus.REQUESTED
            if task_id in self._active:
                self._repository.save(task)
                self._events.publish("task.cancellation_requested", {"task_id": task_id})
                return task
            if (
                not task.recovery_safe
                or task.state is TaskState.RUNNING
                or any(step.state is TaskStepState.RUNNING for step in task.steps)
            ):
                # No live owner exists to prove that the interrupted operation
                # stopped. Preserve the uncertainty instead of claiming success.
                if task.state is TaskState.RUNNING:
                    task.state = transition_task(task.state, TaskState.PAUSED)
                task.recovery_safe = False
                task.failure_code = "execution_outcome_uncertain"
                if task.cancellation_status is CancellationStatus.REQUESTED:
                    task.cancellation_status = CancellationStatus.UNCERTAIN
                self._repository.save(task)
                self._events.publish("task.cancellation_uncertain", {"task_id": task_id})
                return task
            self._cancel_pending_steps(task)
            task.state = transition_task(task.state, TaskState.CANCELLED)
            task.cancellation_status = CancellationStatus.CONFIRMED
            task.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._repository.save(task)
            self._events.publish("task.cancelled", {"task_id": task_id})
            return task

    @staticmethod
    def _cancel_pending_steps(task: Task) -> None:
        for step in task.steps:
            if step.state is TaskStepState.PENDING:
                step.state = transition_step(step.state, TaskStepState.CANCELLED)

    def cancellation_event(self, task_id: str) -> threading.Event:
        return self._cancellations.setdefault(task_id, threading.Event())

    def finish_cancellation(self, task_id: str) -> Task:
        """Confirm cancellation after active execution has terminated.

        Cancellation is confirmed only after termination is established.
        No later step starts. Uncertain termination results in quarantine.
        """
        with self._lock:
            task = self._repository.get(task_id)
            # Idempotent: already-cancelled tasks remain cancelled.
            if task.state is TaskState.CANCELLED:
                return task
            # Confirm that no step is still running; if any step remains
            # RUNNING, termination is uncertain and must be quarantined.
            if any(step.state is TaskStepState.RUNNING for step in task.steps):
                task.state = TaskState.PAUSED
                task.recovery_safe = False
                task.failure_code = "execution_outcome_uncertain"
                task.cancellation_status = CancellationStatus.UNCERTAIN
                task.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
                self._repository.save(task)
                self._events.publish("task.cancellation_uncertain", {"task_id": task_id})
                return task
            # Cancel any remaining pending steps; no later step starts.
            self._cancel_pending_steps(task)
            # Also cancel any still-running steps (termination established).
            for step in task.steps:
                if step.state is TaskStepState.RUNNING:
                    step.state = transition_step(step.state, TaskStepState.CANCELLED)
            task.state = transition_task(task.state, TaskState.CANCELLED)
            task.cancellation_status = CancellationStatus.CONFIRMED
            task.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._repository.save(task)
            self._events.publish("task.cancelled", {"task_id": task_id})
            return task

    def update_step(self, task_id: str, step_id: str, **changes: Any) -> TaskStep:
        with self._lock:
            task = self._repository.get(task_id)
            for step in task.steps:
                if step.step_id == step_id:
                    for key, value in changes.items():
                        setattr(step, key, value)
                    self._repository.save(task)
                    return step
            raise KeyError(f"step not found: {step_id}")

    def transition_task_state(self, task_id: str, target: TaskState) -> Task:
        with self._lock:
            task = self._repository.get(task_id)
            task.state = transition_task(task.state, target)
            self._repository.save(task)
            return task

    def update_task(self, task_id: str, **changes: Any) -> Task:
        """Persist arbitrary task field changes via the manager API.

        Used by callers that hold only a task snapshot: mutations are applied
        to the current repository state and saved, so snapshot staleness can
        not clobber concurrent transitions.
        """
        with self._lock:
            task = self._repository.get(task_id)
            for key, value in changes.items():
                setattr(task, key, value)
            self._repository.save(task)
            return task

    def transition_step_state(self, task_id: str, step_id: str, target: TaskStepState) -> TaskStep:
        with self._lock:
            task = self._repository.get(task_id)
            for step in task.steps:
                if step.step_id == step_id:
                    step.state = transition_step(step.state, target)
                    self._repository.save(task)
                    return step
            raise KeyError(f"step not found: {step_id}")

    def checkpoint(self, task_id: str, value: str) -> Task:
        with self._lock:
            task = self._repository.get(task_id)
            task.checkpoint = value
            self._repository.save(task)
            return task

    def assess_recovery(self, task_id: str) -> dict[str, Any]:
        """Structured recovery assessment based on authoritative persisted records.

        Determines:
        - What was the original objective?
        - Which plan was being executed?
        - Which steps completed successfully?
        - Which step failed?
        - What was the failure reason?
        - Were there partial side effects?
        - Is the execution outcome known or uncertain?
        - Can the task safely continue?
        - Is human intervention required?
        - Does the plan need revision?

        Returns a dictionary with the recovery assessment. Never converts
        uncertainty into an assumption of success.
        """
        with self._lock:
            task = self._repository.get(task_id)
        assessment: dict[str, Any] = {
            "task_id": task_id,
            "objective_id": task.objective_id,
            "original_request": task.request or task.title or "",
            "original_objective_state": task.state.value,
            "plan_hash": task.plan_hash,
            "approval_status": task.approval_status,
            "recovery_safe": task.recovery_safe,
            "cancellation_status": task.cancellation_status.value,
            "failure_code": task.failure_code,
            "steps": [],
            "recovery_decision": task.recovery_decision.value,
            "side_effects_uncertain": False,
            "can_resume_safely": False,
            "requires_replanning": False,
            "requires_new_approval": False,
            "requires_human_intervention": False,
            "terminal_failure": False,
            "completed_step_ids": [],
            "failed_step_ids": [],
            "pending_step_ids": [],
            "uncertain_step_ids": [],
        }

        # Classify each step
        for step in task.steps:
            step_info = {
                "step_id": step.step_id,
                "sequence": step.sequence,
                "capability_id": step.capability_id,
                "state": step.state.value,
                "idempotency": step.idempotency.value,
                "has_output": step.output is not None,
                "has_error": bool(step.error),
                "outcome": step.outcome,
                "side_effects_uncertain": step.side_effects_uncertain,
                "recovery_decision": step.recovery_decision.value,
            }
            assessment["steps"].append(step_info)

            state = step.state
            if state is TaskStepState.COMPLETED:
                assessment["completed_step_ids"].append(step.step_id)
                # If idempotency is not read_only and side effects are uncertain,
                # we cannot safely resume
                if (
                    step.idempotency is not IdempotencyClass.READ_ONLY
                    and step.side_effects_uncertain
                ):
                    assessment["side_effects_uncertain"] = True
            elif state is TaskStepState.FAILED:
                assessment["failed_step_ids"].append(step.step_id)
            elif state is TaskStepState.PENDING:
                assessment["pending_step_ids"].append(step.step_id)
            elif state is TaskStepState.RUNNING:
                assessment["uncertain_step_ids"].append(step.step_id)
                assessment["side_effects_uncertain"] = True
            elif state is TaskStepState.CANCELLED:
                pass  # cancelled steps are explicitly handled
            elif state is TaskStepState.SKIPPED:
                pass  # skipped steps are explicitly handled

        # Determine recovery decision based on authoritative records
        # Never convert uncertainty into an assumption of success
        has_pending = len(assessment["pending_step_ids"]) > 0
        has_failed = len(assessment["failed_step_ids"]) > 0
        has_uncertain = len(assessment["uncertain_step_ids"]) > 0
        has_non_idempotent_failed = any(
            step.idempotency is not IdempotencyClass.READ_ONLY
            and step.step_id in assessment["failed_step_ids"]
            for step in task.steps
        )

        # Terminal failure: all steps either completed or failed, no uncertain paths
        if not has_pending and not has_uncertain:
            if has_failed and not has_non_idempotent_failed:
                # All steps completed or failed in a known way; task can be assessed
                assessment["recovery_decision"] = RecoveryDecision.TERMINAL_FAILURE.value
                assessment["terminal_failure"] = True
            elif not has_failed:
                # All steps completed successfully
                assessment["recovery_decision"] = RecoveryDecision.SAFE_TO_RESUME.value
                assessment["can_resume_safely"] = True
            else:
                # Some steps failed but no uncertain side effects
                assessment["recovery_decision"] = RecoveryDecision.REQUIRES_REPLANNING.value
                assessment["requires_replanning"] = True
        elif has_pending and not has_uncertain and not has_non_idempotent_failed:
            # Pending steps exist but no uncertain in-flight side effects.
            # If all completed steps have their side effects already determined
            # (side_effects_uncertain=False), the task can safely resume;
            # otherwise require replanning to address the uncertain completed steps.
            completed_step_map = {step.step_id: step for step in task.steps}
            if all(
                completed_step_map[sid].side_effects_uncertain is False
                for sid in assessment["completed_step_ids"]
                if sid in completed_step_map
            ):
                # Safe to resume: completed steps have no uncertain side effects,
                # pending steps can proceed from where we left off.
                assessment["recovery_decision"] = RecoveryDecision.SAFE_TO_RESUME.value
                assessment["can_resume_safely"] = True
            else:
                # Completed steps have uncertain side effects; require replanning.
                assessment["recovery_decision"] = RecoveryDecision.REQUIRES_REPLANNING.value
                assessment["requires_replanning"] = True
        elif has_uncertain and not has_failed:
            # Uncertain outcome from in-flight side effects, no failures yet
            assessment["recovery_decision"] = RecoveryDecision.UNCERTAIN_OUTCOME.value
            assessment["side_effects_uncertain"] = True
            assessment["requires_human_intervention"] = True
        elif has_uncertain and has_failed:
            # Both uncertain side effects and failures
            assessment["recovery_decision"] = RecoveryDecision.REQUIRES_HUMAN_INTERVENTION.value
            assessment["requires_human_intervention"] = True
            assessment["side_effects_uncertain"] = True
        elif has_non_idempotent_failed:
            # Non-idempotent operation failed - cannot safely resume
            assessment["recovery_decision"] = RecoveryDecision.REQUIRES_REPLANNING.value
            assessment["requires_replanning"] = True
            assessment["side_effects_uncertain"] = True

        # Check if new approval is required for replanning
        if assessment["requires_replanning"] and task.approval_status != "approved":
            assessment["requires_new_approval"] = True

        logging.getLogger(__name__).info(
            "recovery_assessment task=%s decision=%s", task_id, assessment["recovery_decision"]
        )
        return assessment

    def recover_task(self, task_id: str) -> Task:
        """Recover a task after interruption or restart, based on authoritative records.

        Returns the task to a safe state for continued execution or replanning.
        The recovery decision is based on persisted step states and execution results,
        not on AI conversational recollection.
        """
        # Recovery must not acquire competing ownership; reject if active.
        with self._lock:
            if task_id in self._active:
                raise TaskAlreadyRunning(f"task {task_id} has an active execution owner")
        # Perform structured recovery assessment
        assessment = self.assess_recovery(task_id)

        # Apply recovery decision
        # Re-read task after assessment (may have been modified)
        with self._lock:
            task = self._repository.get(task_id)

        if assessment["recovery_decision"] == RecoveryDecision.SAFE_TO_RESUME.value:
            # Safe to resume: no uncertain side effects, no pending uncertain work
            # Transition running steps to paused, preserve completed work
            with self._lock:
                task = self._repository.get(task_id)
                task.state = TaskState.PAUSED
                task.recovery_safe = True
                task.recovery_decision = RecoveryDecision.SAFE_TO_RESUME
                task.last_recovery_at = datetime.datetime.now(datetime.UTC).isoformat()
                task.recovery_reason = "safe recovery: all side effects determined"
                # Mark completed steps as persisted
                for step in task.steps:
                    if step.state is TaskStepState.COMPLETED:
                        step.completed_steps_persisted = True
                self._repository.save(task)
                logging.getLogger(__name__).info("task %s recovered SAFE_TO_RESUME", task_id)

        elif assessment["recovery_decision"] == RecoveryDecision.REQUIRES_REPLANNING.value:
            # Requires replanning: preserve completed work, revise plan
            with self._lock:
                task = self._repository.get(task_id)
                task.state = TaskState.PAUSED
                task.recovery_safe = False
                task.recovery_decision = RecoveryDecision.REQUIRES_REPLANNING
                task.last_recovery_at = datetime.datetime.now(datetime.UTC).isoformat()
                task.recovery_reason = "recovery requires replanning: failed or uncertain steps"
                # Preserve completed steps, mark failed/uncertain
                for step in task.steps:
                    if step.state is TaskStepState.COMPLETED:
                        step.completed_steps_persisted = True
                    elif step.state is TaskStepState.FAILED:
                        step.side_effects_uncertain = False  # Failed is known
                    elif step.state is TaskStepState.RUNNING:
                        step.state = TaskStepState.CANCELLED
                        step.ended_at = datetime.datetime.now(datetime.UTC).isoformat()
                        step.outcome = "cancelled"
                        step.error = "step cancelled during recovery"
                # Generate a revised plan based on the recovery assessment.
                # The planner generates new steps that preserve completed work
                # and address the failed/uncertain steps.
                # Use a deterministic planner that respects completed steps.
                # The revised plan will have a new digest, requiring fresh approval.
                revised_steps = self._generate_revised_plan(task, assessment)
                # Set the revised plan on the task with a new digest.
                task = self.set_plan(
                    task.task_id,
                    revised_steps,
                    plan_hash=self._compute_plan_hash(task, revised_steps),
                )
                logging.getLogger(__name__).info(
                    "task %s recovered REQUIRES_REPLANNING with revised plan", task_id
                )

        elif assessment["recovery_decision"] == RecoveryDecision.UNCERTAIN_OUTCOME.value:
            # Uncertain outcome: quarantine the task, do not execute
            with self._lock:
                task = self._repository.get(task_id)
                if task.state is not TaskState.PAUSED:
                    task.state = TaskState.PAUSED
                task.recovery_safe = False
                task.recovery_decision = RecoveryDecision.UNCERTAIN_OUTCOME
                task.last_recovery_at = datetime.datetime.now(datetime.UTC).isoformat()
                task.recovery_reason = (
                    "execution outcome uncertain: in-flight side effects may have occurred"
                )
                task.failure_code = "unsafe_recovery_requires_review"
                # Mark running steps as uncertain
                for step in task.steps:
                    if step.state is TaskStepState.RUNNING:
                        step.side_effects_uncertain = True
                self._repository.save(task)
                logging.getLogger(__name__).info("task %s recovered UNCERTAIN_OUTCOME", task_id)

        elif assessment["recovery_decision"] == RecoveryDecision.REQUIRES_HUMAN_INTERVENTION.value:
            # Human intervention required
            with self._lock:
                task = self._repository.get(task_id)
                task.state = TaskState.PAUSED
                task.recovery_safe = False
                task.recovery_decision = RecoveryDecision.REQUIRES_HUMAN_INTERVENTION
                task.last_recovery_at = datetime.datetime.now(datetime.UTC).isoformat()
                task.recovery_reason = (
                    "human intervention required: uncertain side effects and failures"
                )
                for step in task.steps:
                    if step.state is TaskStepState.RUNNING:
                        step.side_effects_uncertain = True
                self._repository.save(task)
                logging.getLogger(__name__).info(
                    "task %s recovered REQUIRES_HUMAN_INTERVENTION", task_id
                )

        elif assessment["recovery_decision"] == RecoveryDecision.TERMINAL_FAILURE.value:
            # Terminal failure: task is finished, no recovery needed
            with self._lock:
                task = self._repository.get(task_id)
                task.state = TaskState.FAILED
                task.recovery_safe = True
                task.recovery_decision = RecoveryDecision.TERMINAL_FAILURE
                task.last_recovery_at = datetime.datetime.now(datetime.UTC).isoformat()
                task.recovery_reason = "terminal failure: all steps resolved"
                self._repository.save(task)
                logging.getLogger(__name__).info("task %s recovered TERMINAL_FAILURE", task_id)

        else:
            # Default safe recovery - preserve state
            with self._lock:
                task = self._repository.get(task_id)
                task.state = TaskState.PAUSED
                task.recovery_safe = False
                task.recovery_decision = RecoveryDecision.UNCERTAIN_OUTCOME
                task.last_recovery_at = datetime.datetime.now(datetime.UTC).isoformat()
                task.recovery_reason = "default recovery: uncertain outcome"
                self._repository.save(task)

        return task

    def _compute_plan_hash(self, task: Task, steps: list[TaskStep]) -> str:
        """Compute a deterministic plan digest for the given steps.

        This is the same algorithm used by the agent.plan_digest method,
        ensuring that any change to the plan invalidates the approval.

        Args:
            task: The task whose request is used in the hash.
            steps: The plan steps to hash.
        """
        # Use the task's request as the plan request
        req = task.request or task.title or ""
        # Build canonical steps similar to plan_digest
        from orion.capabilities.mock import register_mock_capabilities
        from orion.capabilities.registry import CapabilityRegistry

        registry = CapabilityRegistry()
        register_mock_capabilities(registry)
        canonical_steps = []
        for step in steps:
            capability = registry.get(step.capability_id)
            canonical_steps.append(
                {
                    "step_id": step.step_id,
                    "capability_id": step.capability_id,
                    "capability_version": capability.version,
                    "input": step.input,
                    "review_preview": step.review_preview,
                    "expected_outcome": step.expected_outcome,
                    "dependencies": step.dependencies,
                    "risk": capability.risk.value,
                    "scopes": capability.required_scopes,
                    "resources": capability.resource_fields,
                    "idempotency": capability.idempotency.value,
                    "timeout_s": min(step.timeout_s, capability.timeout_s),
                    "available": capability.available,
                }
            )
        payload = json.dumps(
            {"request": req, "steps": canonical_steps},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _generate_revised_plan(self, task: Task, assessment: dict[str, Any]) -> list[TaskStep]:
        """Generate a revised plan based on the recovery assessment.

        Preserves completed steps and generates new steps for failed/uncertain
        steps. Uses the deterministic real planner and the real capability set.
        """
        from orion.agent.planner import RulesPlanner

        # Get available capabilities
        from orion.capabilities.real import register_real_capabilities
        from orion.capabilities.registry import CapabilityRegistry

        registry = CapabilityRegistry()
        register_real_capabilities(registry)
        available = registry.list_ids()

        # Create a simple objective from the original request
        from orion.tasks.models import Objective

        objective = Objective(request=task.request or task.title or "")

        # Plan the objective
        planner = RulesPlanner()
        planned = planner.plan(objective, available)

        # Convert planner output to TaskStep objects, preserving completed work
        task_steps: list[TaskStep] = []
        completed_step_ids = {
            s.step_id
            for s in task.steps
            if s.state is TaskStepState.COMPLETED and s.completed_steps_persisted
        }

        # Track completed step indices
        completed_indices: dict[str, int] = {}
        step_id_to_index: dict[str, int] = {}
        for i, step in enumerate(task.steps):
            step_id_to_index[step.step_id] = i
            if step.step_id in completed_step_ids:
                completed_indices[step.step_id] = i

        # Build task steps from the planner output
        for i, ps in enumerate(planned):
            # Determine idempotency: use original if step was completed, else default
            if (
                ps.capability_id in step_id_to_index
                and step_id_to_index[ps.capability_id] in completed_indices
            ):
                # Step was completed originally - preserve its idempotency
                original_idx = step_id_to_index[ps.capability_id]
                original_step = task.steps[original_idx]
                idem = original_step.idempotency.value
            else:
                # New or failed step - use default
                idem = IdempotencyClass.NON_IDEMPOTENT.value

            try:
                IdempotencyClass(idem)
            except (TypeError, ValueError):
                idem = IdempotencyClass.NON_IDEMPOTENT.value

            # Get input from planner output or original step
            step_input = dict(ps.input) if hasattr(ps, "input") else {}
            timeout_s = float(getattr(ps, "timeout_s", 30.0))
            expected_outcome = getattr(ps, "expected_outcome", "")

            # If this step was originally completed, preserve its input/outcome
            if ps.capability_id in completed_indices:
                original_idx = completed_indices[ps.capability_id]
                original_step = task.steps[original_idx]
                step_input = dict(original_step.input)
                expected_outcome = original_step.expected_outcome

            step = TaskStep(
                task_id=task.task_id,
                sequence=i + 1,
                capability_id=ps.capability_id,
                capability_version="1",
                input=step_input,
                idempotency=IdempotencyClass(idem),
                timeout_s=timeout_s,
                expected_outcome=expected_outcome[:500],
                review_preview="",
                dependencies=[],
                risk=task.steps[min(i, len(task.steps) - 1)].risk if i < len(task.steps) else "low",
                approval_required=True,  # Revised plan requires fresh approval
            )
            task_steps.append(step)

        return task_steps

    def begin_proposal(self, task_id: str) -> Task:
        """Claim an unplanned objective while keeping it non-executable."""
        with self._lock:
            task = self._repository.get(task_id)
            if task.state in _TERMINAL_STATES:
                raise TaskIsTerminal(f"task {task_id} is already {task.state.value}")
            if task.state is not TaskState.CREATED:
                raise TaskOperationError("only a created task can be planned")
            if task_id in self._active:
                raise TaskAlreadyRunning(f"task {task_id} is already being planned")
            if task.cancellation_status is not CancellationStatus.NONE:
                raise TaskOperationError("cancelled objectives cannot be planned")
            self._active.add(task_id)
            return task

    def set_plan(self, task_id: str, steps: list[TaskStep], plan_hash: str) -> Task:
        """Store the approved plan steps and digest on the task.

        This persists the plan so it can be validated later during
        approval and execution. The plan hash binds the steps to the
        approval; any change invalidates the approval.

        After setting the plan, the task transitions to AWAITING_APPROVAL
        so it can be reviewed and approved before execution.
        """
        if self._autonomy_policy is not None:
            from orion.autonomy import evaluate_limits

            estimated_duration = int(
                sum(float(getattr(step, "timeout_s", 0) or 0) for step in steps)
            )
            allowed, reason = evaluate_limits(self._autonomy_policy, len(steps), estimated_duration)
            if not allowed:
                raise TaskOperationError(f"autonomy policy rejected the plan: {reason}")
        with self._lock:
            task = self._repository.get(task_id)
            for step in steps:
                step.task_id = task_id
            task.steps = steps
            task.plan_hash = plan_hash
            # Transition to AWAITING_APPROVAL so the plan can be reviewed.
            # This is allowed from CREATED or PLANNED state.
            if task.state in (TaskState.CREATED, TaskState.PLANNED):
                task.state = TaskState.AWAITING_APPROVAL
                task.approval_status = "pending"
            self._repository.save(task)
            logging.getLogger(__name__).info(
                "plan set for task %s (hash=%s...)", task_id, plan_hash[:8] if plan_hash else "none"
            )
            return task
