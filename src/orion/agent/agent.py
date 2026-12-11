"""Resident agent orchestration for Orion."""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import inspect
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from orion.agent.models import VerificationResult
from orion.agent.planner import Planner, RulesPlanner
from orion.capabilities.executor import CapabilityExecutor
from orion.capabilities.registry import CapabilityRegistry
from orion.experience.manager import ExperienceRecorder
from orion.tasks.manager import (
    TaskAlreadyRunning,
    TaskApprovalRequired,
    TaskIsTerminal,
    TaskManager,
    TaskNeedsRecovery,
    TaskPlanChanged,
)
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
from orion.tasks.state_machine import can_transition_task


class ResidentAgent:
    def __init__(
        self,
        *,
        task_manager: TaskManager | None = None,
        registry: CapabilityRegistry | None = None,
        planner: Planner | None = None,
        executor: CapabilityExecutor | None = None,
        verifier: Callable[[Task, list[Any]], VerificationResult] | None = None,
        experience_recorder: ExperienceRecorder | None = None,
    ) -> None:
        self.task_manager = task_manager or TaskManager()
        self.registry = registry or CapabilityRegistry()
        # A real deterministic planner is the default; a mock planner must be
        # injected explicitly so a mock can never masquerade as the default.
        self.planner = planner or RulesPlanner()
        self.executor = executor or CapabilityExecutor(self.registry)
        self.verifier = verifier or self._default_verifier
        self.experience_recorder = experience_recorder
        self._lock = threading.RLock()

    def _capture_experience(self, task: Task, observations: list[Any]) -> None:
        """Record a task episode for the learning pipeline, if capture is wired."""
        if self.experience_recorder is None:
            return
        # Experience capture is best-effort; never break task execution.
        with contextlib.suppress(Exception):
            self.experience_recorder.capture_from_task(task, observations)

    def submit_objective(
        self, request: str, *, request_id: str | None = None, metadata: dict[str, Any] | None = None
    ) -> Objective:
        objective = self.task_manager.create_objective(request, metadata=metadata)
        return objective

    def accept_objective(
        self, request: str, *, request_id: str | None = None, metadata: dict[str, Any] | None = None
    ) -> Task:
        """Persist a new objective without planning or executing it inline.

        Used by Core.submit_objective() to create a durable task that can
        later be planned and executed through the normal pipeline.
        """
        objective = self.task_manager.create_objective(request, metadata=metadata)
        return self.task_manager.create_task(objective, title=request[:80], request_id=request_id)

    def propose_claimed_task(self, task_id: str) -> Task:
        """Generate and persist a plan for review without executing capabilities.

        If the task was previously recovered and requires replanning,
        the agent will generate a revised plan based on the recovery assessment.
        """
        try:
            task = self.task_manager.get_task(task_id)
            cancel_event = self.task_manager.cancellation_event(task_id)
            if cancel_event.is_set():
                return self.task_manager.finish_cancellation(task_id)
            objective = Objective(
                objective_id=task.objective_id, request=task.request or task.title
            )
            planned = self.plan_objective(objective)
            try:
                steps = self._build_task_steps(planned)
            except ValueError as exc:
                # One bounded repair attempt: the model gets the application's
                # rejection reason and must correct its arguments. A second
                # failure is final and fails the task closed.
                planned = self.plan_objective(objective, repair_hint=str(exc))
                steps = self._build_task_steps(planned)
            if cancel_event.is_set():
                return self.task_manager.finish_cancellation(task_id)
            digest = self.plan_digest(task.request or task.title, steps, self.registry)
            return self.task_manager.set_plan(task_id, steps, plan_hash=digest)
        except Exception as exc:
            task = self.task_manager.get_task(task_id)
            # On planning failure, mark task as failed
            if task.cancellation_status.value == "requested":
                return self.task_manager.finish_cancellation(task_id)
            return self.task_manager.update_task(
                task_id,
                state=TaskState.FAILED,
                failure_code=f"planning_failed:{type(exc).__name__}",
                result_summary="Objective planning or capability validation failed.",
                finished_at=datetime.datetime.now(datetime.UTC).isoformat(),
            )
        finally:
            # Release proposal ownership acquired by begin_proposal; never
            # leave stale `_active` entries that block later execution.
            with self.task_manager._lock:
                self.task_manager._active.discard(task_id)

    def plan_objective(self, objective: Objective, *, repair_hint: str | None = None) -> list[Any]:
        available = self.registry.list_ids()
        parameters = inspect.signature(self.planner.plan).parameters
        keywords: dict[str, Any] = {}
        if "cancel_event" in parameters:
            keywords["cancel_event"] = None
        if "capability_specs" in parameters:
            keywords["capability_specs"] = self._capability_specs()
        if repair_hint and "repair_hint" in parameters:
            keywords["repair_hint"] = repair_hint
        return self.planner.plan(objective, available, **keywords)

    def _capability_specs(self) -> list[dict[str, Any]]:
        """Return structured capability specs for planners that request them."""
        return [cap.as_dict() for cap in self.registry.list()]

    def _build_task_steps(self, planned: list[Any]) -> list[TaskStep]:
        if not isinstance(planned, list) or not 1 <= len(planned) <= 32:
            raise ValueError("planner must return between 1 and 32 steps")
        task_steps: list[TaskStep] = []
        previous_step: str | None = None
        for i, ps in enumerate(planned):
            try:
                IdempotencyClass(ps.idempotency)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"planner returned invalid idempotency classification for "
                    f"{ps.capability_id!r}: {ps.idempotency!r}"
                ) from exc
            try:
                input_value = dict(ps.input)
                timeout_s = float(ps.timeout_s)
                expected_outcome = ps.expected_outcome
                if not 0 < timeout_s <= 300 or not isinstance(expected_outcome, str):
                    raise ValueError("planner returned invalid step limits or outcome")
                declared_capability = self.registry.get(ps.capability_id)
                review_preview = ""
                if declared_capability.plan_preparer is not None:
                    input_value, review_preview = declared_capability.plan_preparer(input_value)
                    if not isinstance(input_value, dict) or not isinstance(review_preview, str):
                        raise ValueError("capability plan preparer returned invalid review data")
                probe = TaskStep(
                    capability_id=ps.capability_id,
                    input=input_value,
                    timeout_s=timeout_s,
                )
                capability = self.executor.validate_plan_step(probe)
            except KeyError as exc:
                raise ValueError(
                    f"planner referenced unknown capability: {ps.capability_id!r}"
                ) from exc
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"planner returned invalid input for {ps.capability_id!r}: {exc}"
                ) from exc
            # Persist the classification from the registered capability, not
            # the planner. Planner output is untrusted and cannot downgrade a
            # side effect to read-only for crash recovery.
            idem = IdempotencyClass(capability.idempotency.value)
            step = TaskStep(
                task_id="",
                sequence=i + 1,
                capability_id=ps.capability_id,
                capability_version=capability.version,
                input=input_value,
                idempotency=idem,
                timeout_s=timeout_s,
                expected_outcome=expected_outcome[:500],
                review_preview=review_preview[:12000],
                dependencies=[previous_step] if previous_step else [],
                risk=capability.risk.value,
                approval_required=(
                    capability.risk.value != "low"
                    or capability.idempotency is not IdempotencyClass.READ_ONLY
                    or bool(capability.required_scopes)
                    or bool(capability.resource_fields)
                ),
            )
            task_steps.append(step)
            previous_step = step.step_id
        return task_steps

    @staticmethod
    def plan_digest(request: str, steps: list[TaskStep], registry: CapabilityRegistry) -> str:
        """Hash the exact validated plan and trusted capability policy metadata.

        This creates a deterministic digest over the objective, user inputs,
        dependencies and trusted capability metadata. Any change to the plan
        invalidates the approval.
        """
        canonical_steps = []
        for step in steps:
            capability = registry.get(step.capability_id)
            canonical_steps.append(
                {
                    "step_id": step.step_id,
                    "capability_id": step.capability_id,
                    "capability_version": capability.version,
                    "input_schema": capability.input_schema,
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
            {"request": request, "steps": canonical_steps},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def create_task_from_objective(
        self,
        objective: Objective,
        *,
        request_id: str | None = None,
        steps: list[Any] | None = None,
    ) -> Task:
        planned = steps if steps is not None else self.plan_objective(objective)
        task_steps: list[TaskStep] = []
        for i, ps in enumerate(planned):
            try:
                IdempotencyClass(ps.idempotency)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"planner returned invalid idempotency classification for "
                    f"{ps.capability_id!r}: {ps.idempotency!r}"
                ) from exc
            try:
                capability = self.registry.get(ps.capability_id)
            except KeyError as exc:
                raise ValueError(
                    f"planner referenced unknown capability: {ps.capability_id!r}"
                ) from exc
            # Apply trusted capability plan preparation so review previews and
            # normalized inputs are available even for directly constructed tasks.
            input_value = dict(ps.input)
            review_preview = ""
            if capability.plan_preparer is not None:
                try:
                    input_value, review_preview = capability.plan_preparer(input_value)
                except Exception as exc:
                    raise ValueError(
                        f"planner returned invalid input for {ps.capability_id!r}: {exc}"
                    ) from exc
                if not isinstance(input_value, dict) or not isinstance(review_preview, str):
                    raise ValueError("capability plan preparer returned invalid review data")
            # Persist the classification from the registered capability, not
            # the planner. Planner output is untrusted and cannot downgrade a
            # side effect to read-only for crash recovery.
            idem = IdempotencyClass(capability.idempotency.value)
            task_steps.append(
                TaskStep(
                    task_id="",
                    sequence=i + 1,
                    capability_id=ps.capability_id,
                    capability_version=capability.version,
                    input=input_value,
                    idempotency=idem,
                    timeout_s=ps.timeout_s,
                    expected_outcome=getattr(ps, "expected_outcome", "")[:500]
                    if isinstance(getattr(ps, "expected_outcome", ""), str)
                    else "",
                    review_preview=review_preview[:12000],
                    risk=capability.risk.value,
                )
            )
        task = self.task_manager.create_task(
            objective, title=objective.request[:80], steps=task_steps, request_id=request_id
        )
        return task

    def submit_and_create_task(
        self, request: str, *, request_id: str | None = None, metadata: dict[str, Any] | None = None
    ) -> Task:
        objective = self.submit_objective(request, request_id=request_id, metadata=metadata)
        # Direct-agent path remains synchronous for callers/tests: persist a
        # CREATED task, generate its reviewable plan, and stop in
        # AWAITING_APPROVAL. Core.submit_objective uses accept_objective plus a
        # worker for the asynchronous Phase 16 flow instead.
        task = self.task_manager.create_task(objective, title=request[:80], request_id=request_id)
        return self.propose_claimed_task(task.task_id)

    def run_task(self, task_id: str) -> Task:
        # Paused, recovery-required tasks must not be rerun even while a prior
        # worker is still unwinding.
        try:
            task = self.task_manager.get_task(task_id)
            if task.state is TaskState.PAUSED and not task.recovery_safe:
                raise TaskNeedsRecovery(
                    f"task {task_id} has uncertain side effects; manual recovery required"
                )
        except TaskNeedsRecovery:
            raise
        # Atomic single-owner acquisition. No parallel remediation. Reject
        # duplicate concurrent execution; never double-count. Released finally.
        with self.task_manager._lock:
            if task_id in self.task_manager._active:
                raise TaskAlreadyRunning(f"task {task_id} already has an active execution owner")
            self.task_manager._active.add(task_id)
        try:
            return self._run_task_owned(task_id)
        finally:
            with self.task_manager._lock:
                self.task_manager._active.discard(task_id)

    def _run_task_owned(self, task_id: str) -> Task:
        task = self.task_manager.get_task(task_id)
        if task.state.name in {"COMPLETED", "FAILED", "CANCELLED", "PARTIAL", "REJECTED"}:
            raise TaskIsTerminal(f"task {task_id} is already {task.state.value}")
        if task.state is TaskState.AWAITING_APPROVAL and task.approval_status != "approved":
            raise TaskApprovalRequired(f"task {task_id} requires plan approval before execution")
        # Detect tampering of an already-approved plan before any side effect.
        if task.approved_plan_hash and task.approval_status == "approved":
            recomputed = self.plan_digest(task.request or task.title, task.steps, self.registry)
            if recomputed != task.approved_plan_hash:
                return self.task_manager.update_task(
                    task_id,
                    state=TaskState.FAILED,
                    failure_code="approved_plan_invalid",
                    finished_at=datetime.datetime.now(datetime.UTC).isoformat(),
                )
        if task.state is TaskState.AWAITING_APPROVAL:
            task = self.task_manager.transition_task_state(task_id, TaskState.PLANNED)
        # Reconcile persisted classifications against trusted capability
        # metadata before any recovery or execution decision.
        for step in task.steps:
            try:
                capability = self.registry.get(step.capability_id)
            except KeyError:
                return self.task_manager.update_task(
                    task_id,
                    state=TaskState.PAUSED,
                    recovery_safe=False,
                    failure_code="unknown_capability_requires_review",
                )
            trusted_idempotency = IdempotencyClass(capability.idempotency.value)
            if step.state is TaskStepState.RUNNING and (
                trusted_idempotency is IdempotencyClass.NON_IDEMPOTENT
            ):
                self.task_manager.update_task(
                    task_id,
                    state=TaskState.PAUSED,
                    recovery_safe=False,
                    failure_code="unsafe_recovery_requires_review",
                )
                raise TaskNeedsRecovery(
                    f"task {task_id} has uncertain side effects; manual recovery required"
                )
            if step.idempotency is not trusted_idempotency:
                self.task_manager.update_step(
                    task_id, step.step_id, idempotency=trusted_idempotency
                )
        task = self.task_manager.get_task(task_id)
        if not task.recovery_safe:
            # Recovery quarantined an ambiguous in-flight side effect. Do not
            # execute later steps until a user reconciles the task explicitly.
            raise TaskNeedsRecovery(
                f"task {task_id} has uncertain side effects; manual recovery required"
            )
        if task.state is TaskState.CREATED:
            task = self.task_manager.transition_task_state(task_id, TaskState.PLANNED)
        if task.state is TaskState.PLANNED:
            task = self.task_manager.transition_task_state(task_id, TaskState.RUNNING)
        self.task_manager.update_task(
            task_id, started_at=task.started_at or datetime.datetime.now(datetime.UTC).isoformat()
        )

        observations: list[Any] = []
        cancel_event = self.task_manager.cancellation_event(task_id)

        for step in task.steps:
            if cancel_event.is_set():
                if step.state is TaskStepState.PENDING:
                    self.task_manager.transition_step_state(
                        task_id, step.step_id, TaskStepState.CANCELLED
                    )
                continue
            if step.state is not TaskStepState.PENDING:
                continue
            self.task_manager.transition_step_state(task_id, step.step_id, TaskStepState.RUNNING)
            step.started_at = datetime.datetime.now(datetime.UTC).isoformat()
            self.task_manager.update_step(task_id, step.step_id, started_at=step.started_at)

            result = self.executor.execute(step, cancel_event=cancel_event)
            observations.append(result)

            # Uncertain outcome: handler timed out. Do not classify side effects
            # as success or failure. Leave step RUNNING, pause task for review.
            if result.get("error_code") == "timeout":
                self.task_manager.update_step(task_id, step.step_id, error=result.get("error"))
                task = self.task_manager.update_task(
                    task_id,
                    state=TaskState.PAUSED,
                    recovery_safe=False,
                    failure_code="execution_outcome_uncertain",
                    recovery_decision=RecoveryDecision.UNCERTAIN_OUTCOME,
                    recovery_reason=(
                        "execution outcome uncertain: handler timed out; "
                        "side effects may have occurred"
                    ),
                    cancellation_status=CancellationStatus.UNCERTAIN,
                )
                self._capture_experience(task, observations)
                return task

            if cancel_event.is_set():
                self.task_manager.transition_step_state(
                    task_id, step.step_id, TaskStepState.CANCELLED
                )
                step.error = "cancelled"
                step.outcome = "cancelled"
                self.task_manager.update_step(
                    task_id, step.step_id, error="cancelled", outcome="cancelled"
                )
                continue

            if result.get("success"):
                step.output = result.get("output")
                step.outcome = "success"
                self.task_manager.transition_step_state(
                    task_id, step.step_id, TaskStepState.COMPLETED
                )
                self.task_manager.update_step(
                    task_id, step.step_id, output=step.output, outcome=step.outcome
                )
            else:
                step.error = result.get("error")
                step.outcome = "failure"
                self.task_manager.transition_step_state(task_id, step.step_id, TaskStepState.FAILED)
                self.task_manager.update_step(
                    task_id, step.step_id, error=step.error, outcome=step.outcome
                )
                # Stop on failure.
                task = self.task_manager.update_task(
                    task_id,
                    state=TaskState.FAILED,
                    failure_code=result.get("error_code", "step_failed"),
                    finished_at=datetime.datetime.now(datetime.UTC).isoformat(),
                )
                self._capture_experience(task, observations)
                return task

        task = self.task_manager.get_task(task_id)
        # Cancellation: if cancellation was requested, confirm cancellation
        # instead of completing/failing. No later step starts.
        if cancel_event.is_set():
            # Finish cancellation: confirm termination, transition to CANCELLED.
            task = self.task_manager.finish_cancellation(task_id)
            self._capture_experience(task, observations)
            self.task_manager.events.publish(
                "task.finished", {"task_id": task_id, "state": task.state.value}
            )
            return task
        # Verification.
        verification = self.verifier(task, observations)
        if verification.success:
            state = TaskState.COMPLETED
        elif any(s.state is TaskStepState.COMPLETED for s in task.steps) and any(
            s.state is TaskStepState.FAILED for s in task.steps
        ):
            state = TaskState.PARTIAL
        else:
            state = TaskState.FAILED
        task = self.task_manager.update_task(
            task_id,
            state=state,
            result_summary=verification.details,
            finished_at=datetime.datetime.now(datetime.UTC).isoformat(),
        )
        self._capture_experience(task, observations)
        self.task_manager.events.publish(
            "task.finished", {"task_id": task_id, "state": task.state.value}
        )
        return task

    def approve_plan(self, task_id: str, plan_hash: str) -> Task:
        """Validate the exact displayed plan and queue it for execution.

        Checks that the plan_hash matches the task's current plan hash,
        sets the approval status, and transitions the task toward execution.
        """
        with self._lock:
            task = self.task_manager.get_task(task_id)
            recomputed_plan_hash = self.plan_digest(
                task.request or task.title, task.steps, self.registry
            )
            if plan_hash == "":
                plan_hash = recomputed_plan_hash
            if task.plan_hash not in ("", plan_hash) or recomputed_plan_hash != plan_hash:
                raise TaskPlanChanged(
                    f"plan_hash {plan_hash!r} does not match task's current plan hash "
                    f"{task.plan_hash!r}"
                )
            if task.approval_status == "approved":
                # Already approved; no-op but return current task state.
                return task
            # Persist the plan first, then mark it approved in durable state.
            self.task_manager.set_plan(task_id, task.steps, plan_hash=plan_hash)
            self.task_manager.update_task(
                task_id, approved_plan_hash=plan_hash, approval_status="approved"
            )
            task = self.task_manager.get_task(task_id)
            # Priority 1: propagate explicit, scoped, one-time permission
            # approvals. Capability-level authorization stays independent;
            # nothing is auto-granted; IDs come from the real PermissionGateway.
            for step in task.steps:
                try:
                    approval_ids = self.executor.prepare_plan_approvals(step)
                except Exception:
                    # Fail closed: do not leave fabricated/partial approvals.
                    task.approval_status = "rejected"
                    task.approved_plan_hash = ""
                    self.task_manager.set_plan(task_id, task.steps, plan_hash=task.plan_hash)
                    raise
                if approval_ids:
                    self.task_manager.update_step(
                        task_id, step.step_id, permission_approval_ids=approval_ids
                    )
            task = self.task_manager.get_task(task_id)
            # Transition to AWAITING_APPROVAL if not already there and legal.
            if task.state is not TaskState.AWAITING_APPROVAL and can_transition_task(
                task.state, TaskState.AWAITING_APPROVAL
            ):
                task = self.task_manager.transition_task_state(task_id, TaskState.AWAITING_APPROVAL)
            self.task_manager.events.publish(
                "plan.approved",
                {
                    "task_id": task_id,
                    "plan_hash": plan_hash,
                    "approval_status": task.approval_status,
                },
            )
            logging.getLogger(__name__).info("task %s plan approved", task_id)
            return task

    def reject_plan(self, task_id: str) -> Task:
        """Reject the proposed plan and reset the task to a replannable state."""
        with self._lock:
            task = self.task_manager.get_task(task_id)
            task.approval_status = "rejected"
            task.approved_plan_hash = ""
            # A rejected plan is terminal: it cannot be executed. Allow a fresh
            # plan only through a new objective/task.
            if can_transition_task(task.state, TaskState.REJECTED):
                task = self.task_manager.transition_task_state(task_id, TaskState.REJECTED)
            # Clear the existing steps so a fresh plan can be built.
            task.steps = []
            task.current_step = 0
            task.plan_hash = ""
            self.task_manager.events.publish(
                "plan.rejected",
                {"task_id": task_id, "approval_status": task.approval_status},
            )
            logging.getLogger(__name__).info("task %s plan rejected", task_id)
            return task

    def claim_task(self, task_id: str) -> Task:
        """Claim a task for execution after plan approval.

        Transitions the task from AWAITING_APPROVAL or PLANNED to RUNNING
        and starts execution through the normal pipeline.
        """
        with self._lock:
            task = self.task_manager.get_task(task_id)
            # Transition AWAITING_APPROVAL -> PLANNED first (allowed by state machine)
            if task.state is TaskState.AWAITING_APPROVAL:
                task = self.task_manager.transition_task_state(task_id, TaskState.PLANNED)
            # Then PLANNED -> RUNNING (also allowed)
            if task.state is not TaskState.RUNNING:
                task = self.task_manager.transition_task_state(task_id, TaskState.RUNNING)
            # Start the execution
            self.task_manager.update_task(
                task_id,
                started_at=task.started_at or datetime.datetime.now(datetime.UTC).isoformat(),
            )
            logging.getLogger(__name__).info("task %s claimed for execution", task_id)
            return task

    def run_claimed_task(self, task_id: str) -> Task:
        """Execute a claimed task through the normal pipeline.

        This is called after claim_task and performs the actual step execution,
        result handling, and state transitions.
        """
        return self.run_task(task_id)

    def cancel_task(self, task_id: str) -> Task:
        return self.task_manager.cancel_task(task_id)

    def _default_verifier(self, task: Task, observations: list[Any]) -> VerificationResult:
        if not task.steps:
            return VerificationResult(success=True, outcome="success", details="no steps")
        # Steps already completed before this run (e.g. safe resume) count
        # toward success; observations cover only steps executed this run.
        pre_completed = sum(
            1
            for s in task.steps
            if s.state is TaskStepState.COMPLETED and s.completed_steps_persisted
        )
        # Evidence is only claimed when a handler returned an output that the
        # executor validated against the capability's declared output contract.
        # A bare "success" from a handler with no output schema is explicitly
        # reported as verification-unavailable, never as verified.
        evidence = [
            obs.get("output")
            for obs in observations
            if obs.get("success") and obs.get("verified") and obs.get("output") is not None
        ]
        if all(obs.get("success") for obs in observations) and len(
            observations
        ) + pre_completed >= len(task.steps):
            if observations and len(evidence) == len(observations):
                return VerificationResult(
                    success=True,
                    outcome="verified",
                    details="all steps succeeded; outputs validated against declared contracts",
                    evidence=evidence,
                )
            if evidence:
                return VerificationResult(
                    success=True,
                    outcome="verified_partial",
                    details="all steps succeeded; some outputs validated against contracts",
                    evidence=evidence,
                )
            return VerificationResult(
                success=True,
                outcome="success",
                details=(
                    "all steps succeeded; verification unavailable (no declared output contracts)"
                ),
            )
        if any(obs.get("success") for obs in observations):
            return VerificationResult(
                success=False, outcome="partial", details="some steps failed", evidence=evidence
            )
        return VerificationResult(success=False, outcome="failure", details="all steps failed")
