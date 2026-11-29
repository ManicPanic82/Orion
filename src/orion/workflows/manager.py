"""Procedure, goal and trigger manager for Orion capability expansion.

State is in-memory by default but can be made durable with an injected
:class:`~orion.workflows.store.WorkflowStore`. The manager never runs
capabilities itself: an action is only *authorised* here, after the stored
permission requirements have been checked against the PermissionGateway.
Every authorisation (including a denial) produces an inspectable record, and
budgets/scopes/stop controls are enforced before an authorisation is returned.

Review state, budgets, stop controls and authorisation history are restored
exactly on restart when a store is supplied. A corrupt store fails closed; it
never silently reverts a revoked procedure or resets a spent budget.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from orion.permissions.models import PermissionDecision
from orion.workflows.models import (
    Budget,
    DailyBriefing,
    Goal,
    Procedure,
    ReviewState,
    Trigger,
    WorkflowAuthorization,
    WorkflowBlockReason,
    WorkflowBudgetExceeded,
    WorkflowDenied,
)


class WorkflowManager:
    def __init__(self, permission_gateway: Any = None, *, store: Any = None) -> None:
        self._gateway = permission_gateway
        self._store = store
        self._procedures: dict[str, Procedure] = {}
        self._goals: dict[str, Goal] = {}
        self._triggers: dict[str, Trigger] = {}
        self._briefings: list[DailyBriefing] = []
        self._authorizations: list[WorkflowAuthorization] = []
        self._goal_budgets: dict[str, Budget] = {}
        self._lock = threading.RLock()
        self._trigger_locks: dict[str, threading.Lock] = {}
        if store is not None:
            self._restore(store)

    # -- durability -------------------------------------------------------

    def _restore(self, store: Any) -> None:
        """Rehydrate reviewed state, budgets and history; fail closed on error."""
        objects = store.load_objects()
        for raw in objects.get("procedure", {}).values():
            item = Procedure.from_dict(raw)
            self._procedures[item.procedure_id] = item
        for raw in objects.get("goal", {}).values():
            item = Goal.from_dict(raw)
            self._goals[item.goal_id] = item
        for raw in objects.get("trigger", {}).values():
            item = Trigger.from_dict(raw)
            self._triggers[item.trigger_id] = item
        for raw in objects.get("goal_budget", {}).values():
            budget = Budget.from_dict(raw)
            goal_id = str(raw.get("goal_id", ""))
            if goal_id:
                self._goal_budgets[goal_id] = budget
        self._authorizations.extend(
            WorkflowAuthorization.from_dict(raw) for raw in store.load_authorizations()
        )
        self._briefings.extend(DailyBriefing.from_dict(raw) for raw in store.load_briefings())

    def _save(self, kind: str, object_id: str, item: Any) -> None:
        if self._store is not None:
            self._store.save_object(kind, object_id, item.as_dict())

    def _save_budget(self, goal_id: str, budget: Budget) -> None:
        if self._store is not None:
            payload = budget.as_dict()
            payload["goal_id"] = goal_id
            self._store.save_object("goal_budget", goal_id, payload)

    # Procedures
    def register_procedure(self, procedure: Procedure) -> Procedure:
        problems = procedure.validate()
        if problems:
            raise ValueError("; ".join(problems))
        with self._lock:
            self._procedures[procedure.procedure_id] = procedure
            self._save("procedure", procedure.procedure_id, procedure)
        return procedure

    def get_procedure(self, procedure_id: str) -> Procedure:
        with self._lock:
            if procedure_id not in self._procedures:
                raise KeyError(f"procedure not found: {procedure_id}")
            return self._procedures[procedure_id]

    def list_procedures(self) -> list[Procedure]:
        with self._lock:
            return list(self._procedures.values())

    def approve_procedure(self, procedure_id: str, approver: str = "user") -> Procedure:
        p = self.get_procedure(procedure_id)
        p.review_state = ReviewState.APPROVED
        p.enabled = True
        self._save("procedure", procedure_id, p)
        return p

    def reject_procedure(self, procedure_id: str) -> Procedure:
        p = self.get_procedure(procedure_id)
        p.review_state = ReviewState.REJECTED
        p.enabled = False
        self._save("procedure", procedure_id, p)
        return p

    def revoke_procedure(self, procedure_id: str) -> Procedure:
        p = self.get_procedure(procedure_id)
        p.review_state = ReviewState.REVOKED
        p.enabled = False
        self._save("procedure", procedure_id, p)
        return p

    def update_permissions(self, procedure_id: str, permissions: list[str]) -> Procedure:
        p = self.get_procedure(procedure_id)
        p.permissions = list(permissions)
        self._save("procedure", procedure_id, p)
        return p

    # Goals
    def create_goal(self, goal: Goal) -> Goal:
        if not goal.name:
            raise ValueError("goal name required")
        with self._lock:
            self._goals[goal.goal_id] = goal
            self._save("goal", goal.goal_id, goal)
        return goal

    def get_goal(self, goal_id: str) -> Goal:
        with self._lock:
            if goal_id not in self._goals:
                raise KeyError(f"goal not found: {goal_id}")
            return self._goals[goal_id]

    def list_goals(self) -> list[Goal]:
        with self._lock:
            return list(self._goals.values())

    def pause_goal(self, goal_id: str) -> Goal:
        g = self.get_goal(goal_id)
        g.enabled = False
        self._save("goal", goal_id, g)
        return g

    def resume_goal(self, goal_id: str) -> Goal:
        g = self.get_goal(goal_id)
        g.enabled = True
        g.stopped = False
        self._save("goal", goal_id, g)
        return g

    def disable_goal(self, goal_id: str) -> Goal:
        g = self.get_goal(goal_id)
        g.enabled = False
        g.stopped = True
        self._save("goal", goal_id, g)
        return g

    # Briefings
    def generate_briefing(self, items: list[dict[str, Any]] | None = None) -> DailyBriefing:
        b = DailyBriefing(items=items or [])
        with self._lock:
            self._briefings.append(b)
            if self._store is not None:
                self._store.append_briefing(b.as_dict())
        return b

    def last_briefing(self) -> DailyBriefing | None:
        with self._lock:
            return self._briefings[-1] if self._briefings else None

    # -- enforcement -----------------------------------------------------

    def _record(self, authorization: WorkflowAuthorization) -> WorkflowAuthorization:
        with self._lock:
            self._authorizations.append(authorization)
            if self._store is not None:
                self._store.append_authorization(authorization.as_dict())
        return authorization

    def _fail(
        self,
        subject_type: str,
        subject_id: str,
        reason: WorkflowBlockReason,
        *,
        details: str = "",
        capability_id: str = "",
        decisions: list[dict[str, Any]] | None = None,
        budget: dict[str, Any] | None = None,
    ) -> None:
        self._record(
            WorkflowAuthorization(
                subject_type=subject_type,
                subject_id=subject_id,
                allowed=False,
                reason=reason.value,
                decisions=decisions or [],
                budget=budget,
            )
        )
        raise WorkflowDenied(reason, details, capability_id=capability_id)

    def _fail_budget(
        self,
        subject_type: str,
        subject_id: str,
        exc: WorkflowBudgetExceeded,
        *,
        decisions: list[dict[str, Any]] | None = None,
    ) -> None:
        self._record(
            WorkflowAuthorization(
                subject_type=subject_type,
                subject_id=subject_id,
                allowed=False,
                reason=WorkflowBlockReason.BUDGET_EXCEEDED.value,
                decisions=decisions or [],
            )
        )
        raise exc

    def _authorize(
        self,
        subject_type: str,
        subject_id: str,
        permissions: list[str],
        *,
        resource: str,
        scope: str,
        args: dict[str, Any] | None,
        task_id: str | None,
    ) -> WorkflowAuthorization:
        """Check stored requirements against the gateway before any action.

        The gateway action is always the stored permission itself: callers
        cannot choose a different action that might match a wider grant.
        """
        if self._gateway is None:
            self._fail(subject_type, subject_id, WorkflowBlockReason.NO_GATEWAY)
        if not permissions:
            self._fail(subject_type, subject_id, WorkflowBlockReason.NO_PERMISSIONS)
        decisions: list[dict[str, Any]] = []
        for capability_id in permissions:
            decision = self._gateway.decide(
                capability_id,
                resource,
                action=capability_id,
                scope=scope,
                args=args,
                task_id=task_id,
            )
            decisions.append(decision.as_dict())
            if decision.decision is not PermissionDecision.ALLOW:
                self._fail(
                    subject_type,
                    subject_id,
                    WorkflowBlockReason.GATEWAY_DENIED,
                    details=f"{capability_id}: {decision.rationale_code}",
                    capability_id=capability_id,
                    decisions=decisions,
                )
        return WorkflowAuthorization(
            subject_type=subject_type,
            subject_id=subject_id,
            decisions=decisions,
        )

    def list_authorizations(self) -> list[WorkflowAuthorization]:
        with self._lock:
            return list(self._authorizations)

    def execute_procedure(
        self,
        procedure_id: str,
        *,
        resource: str = "",
        scope: str = "",
        args: dict[str, Any] | None = None,
        task_id: str | None = None,
        capability_available: Callable[[str], bool] | None = None,
    ) -> WorkflowAuthorization:
        """Authorise a reviewed procedure; no capability is invoked here."""
        procedure = self.get_procedure(procedure_id)
        if procedure.review_state is not ReviewState.APPROVED:
            self._fail(
                "procedure",
                procedure_id,
                WorkflowBlockReason.NOT_APPROVED,
                details=procedure.review_state.value,
            )
        if not procedure.enabled:
            self._fail("procedure", procedure_id, WorkflowBlockReason.DISABLED)
        if capability_available is not None:
            for capability_id in procedure.capability_ids:
                if not capability_available(capability_id):
                    self._fail(
                        "procedure",
                        procedure_id,
                        WorkflowBlockReason.CAPABILITY_UNAVAILABLE,
                        details=capability_id,
                    )
        authorization = self._authorize(
            "procedure",
            procedure_id,
            procedure.permissions,
            resource=resource,
            scope=scope,
            args=args,
            task_id=task_id,
        )
        return self._record(authorization)

    def _goal_permissions(self, goal: Goal) -> list[str]:
        permissions = list(goal.permissions)
        for procedure_id in goal.procedure_ids:
            procedure = self._procedures.get(procedure_id)
            if procedure is None:
                self._fail(
                    "goal",
                    goal.goal_id,
                    WorkflowBlockReason.UNKNOWN_PROCEDURE,
                    details=procedure_id,
                )
            permissions.extend(procedure.permissions)
        return permissions

    def run_goal(
        self,
        goal_id: str,
        *,
        args: dict[str, Any] | None = None,
        task_id: str | None = None,
        calls: int = 1,
        tokens: int = 0,
        seconds: float = 0.0,
    ) -> WorkflowAuthorization:
        """Authorise one bounded goal action; no side effect is performed."""
        goal = self.get_goal(goal_id)
        if goal.stopped:
            self._fail("goal", goal_id, WorkflowBlockReason.STOPPED)
        if not goal.enabled:
            self._fail("goal", goal_id, WorkflowBlockReason.DISABLED)
        permissions = self._goal_permissions(goal)
        authorization = self._authorize(
            "goal",
            goal_id,
            permissions,
            resource=goal.scope,
            scope=goal.scope,
            args=args,
            task_id=task_id,
        )
        budget = self._goal_budgets.get(goal_id)
        if budget is None:
            budget = Budget(
                max_calls=goal.budget_calls,
                max_tokens=goal.budget_tokens,
                max_seconds=goal.budget_seconds,
            )
            self._goal_budgets[goal_id] = budget
        budget.sync_limits(
            calls=goal.budget_calls, tokens=goal.budget_tokens, seconds=goal.budget_seconds
        )
        try:
            budget.consume(calls=calls, tokens=tokens, seconds=seconds)
        except WorkflowBudgetExceeded as exc:
            self._fail_budget("goal", goal_id, exc, decisions=authorization.decisions)
        goal.last_run_at = datetime.now(UTC).isoformat()
        authorization.budget = budget.as_dict()
        with self._lock:
            self._save("goal", goal_id, goal)
            self._save_budget(goal_id, budget)
        return self._record(authorization)

    # -- triggers --------------------------------------------------------

    def register_trigger(self, trigger: Trigger) -> Trigger:
        problems = trigger.validate()
        if problems:
            raise ValueError("; ".join(problems))
        if trigger.goal_id and trigger.goal_id not in self._goals:
            raise ValueError(f"trigger references unknown goal: {trigger.goal_id}")
        if trigger.procedure_id and trigger.procedure_id not in self._procedures:
            raise ValueError(f"trigger references unknown procedure: {trigger.procedure_id}")
        with self._lock:
            self._triggers[trigger.trigger_id] = trigger
            self._save("trigger", trigger.trigger_id, trigger)
        return trigger

    def get_trigger(self, trigger_id: str) -> Trigger:
        with self._lock:
            if trigger_id not in self._triggers:
                raise KeyError(f"trigger not found: {trigger_id}")
            return self._triggers[trigger_id]

    def list_triggers(self) -> list[Trigger]:
        with self._lock:
            return list(self._triggers.values())

    def pause_trigger(self, trigger_id: str) -> Trigger:
        trigger = self.get_trigger(trigger_id)
        trigger.enabled = False
        self._save("trigger", trigger_id, trigger)
        return trigger

    def resume_trigger(self, trigger_id: str) -> Trigger:
        trigger = self.get_trigger(trigger_id)
        if trigger.stopped:
            raise WorkflowDenied(WorkflowBlockReason.STOPPED, "a stopped trigger cannot resume")
        trigger.enabled = True
        self._save("trigger", trigger_id, trigger)
        return trigger

    def stop_trigger(self, trigger_id: str) -> Trigger:
        trigger = self.get_trigger(trigger_id)
        trigger.stopped = True
        trigger.enabled = False
        self._save("trigger", trigger_id, trigger)
        return trigger

    def fire_trigger(
        self,
        trigger_id: str,
        *,
        now: datetime | None = None,
        args: dict[str, Any] | None = None,
        task_id: str | None = None,
        calls: int = 1,
        tokens: int = 0,
        seconds: float = 0.0,
    ) -> WorkflowAuthorization:
        """Evaluate and account for a trigger without executing its capability."""
        # Resolve first so arbitrary unknown IDs cannot grow the lock table.
        self.get_trigger(trigger_id)
        with self._lock:
            trigger_lock = self._trigger_locks.setdefault(trigger_id, threading.Lock())
        with trigger_lock:
            return self._fire_trigger_internal(
                trigger_id,
                now=now,
                args=args,
                task_id=task_id,
                calls=calls,
                tokens=tokens,
                seconds=seconds,
            )

    def _fire_trigger_internal(
        self,
        trigger_id: str,
        *,
        now: datetime | None = None,
        args: dict[str, Any] | None = None,
        task_id: str | None = None,
        calls: int = 1,
        tokens: int = 0,
        seconds: float = 0.0,
    ) -> WorkflowAuthorization:
        """Internal trigger firing logic, protected by per-trigger lock."""
        trigger = self.get_trigger(trigger_id)
        current = now or datetime.now(UTC)

        # -- validate linked targets before any other check --------------------
        if trigger.procedure_id:
            procedure = self.get_procedure(trigger.procedure_id)
            if procedure.review_state is not ReviewState.APPROVED:
                self._fail(
                    "trigger",
                    trigger_id,
                    WorkflowBlockReason.NOT_APPROVED,
                    details=f"procedure {trigger.procedure_id} not approved",
                )
            if not procedure.enabled:
                self._fail(
                    "trigger",
                    trigger_id,
                    WorkflowBlockReason.DISABLED,
                    details=f"procedure {trigger.procedure_id} disabled",
                )
        if trigger.goal_id:
            goal = self.get_goal(trigger.goal_id)
            if goal.stopped:
                self._fail(
                    "trigger",
                    trigger_id,
                    WorkflowBlockReason.STOPPED,
                    details=f"goal {trigger.goal_id} stopped",
                )
            if not goal.enabled:
                self._fail(
                    "trigger",
                    trigger_id,
                    WorkflowBlockReason.DISABLED,
                    details=f"goal {trigger.goal_id} disabled",
                )
            # Validate procedures linked through the goal
            for proc_id in goal.procedure_ids:
                proc = self.get_procedure(proc_id)
                if proc.review_state is not ReviewState.APPROVED:
                    self._fail(
                        "trigger",
                        trigger_id,
                        WorkflowBlockReason.NOT_APPROVED,
                        details=f"goal-linked procedure {proc_id} not approved",
                    )
                if not proc.enabled:
                    self._fail(
                        "trigger",
                        trigger_id,
                        WorkflowBlockReason.DISABLED,
                        details=f"goal-linked procedure {proc_id} disabled",
                    )

        # --- stop / enabled / quiet hours / due / budget gates ---
        if trigger.stopped:
            self._fail("trigger", trigger_id, WorkflowBlockReason.STOPPED)
        if not trigger.enabled:
            self._fail("trigger", trigger_id, WorkflowBlockReason.DISABLED)
        if (
            trigger.quiet_hours is not None
            and trigger.priority != "critical"
            and trigger.quiet_hours.contains(current)
        ):
            self._fail(
                "trigger",
                trigger_id,
                WorkflowBlockReason.QUIET_HOURS,
                details=f"priority={trigger.priority}",
            )
        if not trigger.schedule.is_due(current, trigger.last_fired_at):
            self._fail("trigger", trigger_id, WorkflowBlockReason.NOT_DUE)
        if trigger.max_runs is not None and trigger.run_count >= trigger.max_runs:
            self._fail_budget(
                "trigger",
                trigger_id,
                WorkflowBudgetExceeded("runs", trigger.run_count, trigger.max_runs),
            )

        permissions: list[str] = []
        if trigger.procedure_id:
            permissions.extend(self.get_procedure(trigger.procedure_id).permissions)
        if trigger.goal_id:
            permissions.extend(self._goal_permissions(self.get_goal(trigger.goal_id)))
        authorization = self._authorize(
            "trigger",
            trigger_id,
            permissions,
            resource=trigger.scope,
            scope=trigger.scope,
            args=args,
            task_id=task_id,
        )
        try:
            trigger.budget.consume(calls=calls, tokens=tokens, seconds=seconds)
        except WorkflowBudgetExceeded as exc:
            self._fail_budget("trigger", trigger_id, exc, decisions=authorization.decisions)
        trigger.run_count += 1
        trigger.last_fired_at = current.isoformat()
        authorization.budget = trigger.budget.as_dict()
        self._save("trigger", trigger_id, trigger)
        return self._record(authorization)
