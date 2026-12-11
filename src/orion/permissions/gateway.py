"""Permission gateway for Orion."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from orion.autonomy import (
    AutonomyLevel,
    AutonomyPolicy,
    evaluate_autonomy,
    policy_from_dict,
    policy_to_dict,
)
from orion.permissions.models import (
    ApprovalRequest,
    ApprovalStatus,
    AuditRecord,
    AutonomyMode,
    PermissionDecision,
    PermissionGrant,
    PolicyDecision,
    canonicalize_resource,
)
from orion.permissions.store import PermissionState, PermissionStore

log = logging.getLogger(__name__)

# The user-facing autonomy policy is authoritative when present; the gateway
# mode is its enforcement projection. INDEPENDENT is never derived from a
# policy: it is an explicit, grant-only posture.
_POLICY_TO_MODE: dict[AutonomyLevel, AutonomyMode] = {
    AutonomyLevel.MANUAL: AutonomyMode.RESTRICTED,
    AutonomyLevel.ASSISTED: AutonomyMode.ASSIST,
    AutonomyLevel.LIMITED: AutonomyMode.SUPERVISED,
    AutonomyLevel.SUPERVISED: AutonomyMode.SUPERVISED,
}


class PermissionGateway:
    def __init__(
        self,
        *,
        mode: AutonomyMode = AutonomyMode.SUPERVISED,
        paused: bool = False,
        store: PermissionStore | None = None,
        policy: AutonomyPolicy | None = None,
    ) -> None:
        self._mode = mode
        self._paused = paused
        self._store = store
        self._policy = policy
        self._grants: dict[str, PermissionGrant] = {}
        self._approvals: dict[str, ApprovalRequest] = {}
        self._audit: list[AuditRecord] = []
        self._lock = threading.RLock()
        if store is not None:
            self._restore(store)

    def _restore(self, store: PermissionStore) -> None:
        """Rehydrate durable permission state; unreadable state grants nothing."""
        try:
            state = store.load()
        except Exception:
            log.exception("permission state could not be loaded; starting with no grants")
            state = PermissionState(grants={}, approvals={}, audit=[], policy=None)
        self._grants = state.grants
        self._approvals = state.approvals
        self._audit = state.audit
        if self._policy is None and state.policy is not None:
            try:
                self._policy = policy_from_dict(state.policy)
            except (TypeError, ValueError, KeyError):
                # A malformed persisted policy must not grant extra authority;
                # the gateway keeps its explicit mode and records the problem.
                log.exception("persisted autonomy policy is invalid; ignoring it")
                self._policy = None

    def _on_persistence_failure(self, operation: str) -> None:
        """Fail closed: never retain unverifiable authority in memory."""
        log.exception("permission state could not be persisted during %s", operation)
        self._grants.clear()
        self._approvals.clear()

    def _save_grant(self, grant: PermissionGrant) -> None:
        if self._store is None:
            return
        try:
            self._store.save_grant(grant)
        except Exception:
            self._on_persistence_failure("grant save")

    def _save_approval(self, approval: ApprovalRequest) -> None:
        if self._store is None:
            return
        try:
            self._store.save_approval(approval)
        except Exception:
            self._on_persistence_failure("approval save")

    # -- mode / pause ----------------------------------------------------

    @property
    def mode(self) -> AutonomyMode:
        if self._policy is not None:
            return _POLICY_TO_MODE[self._policy.level]
        return self._mode

    def set_mode(self, mode: AutonomyMode) -> None:
        """Set the fallback mode; an autonomy policy remains authoritative."""
        with self._lock:
            self._mode = mode

    @property
    def autonomy_policy(self) -> AutonomyPolicy | None:
        """The single persisted autonomy policy, if one is configured."""
        with self._lock:
            return copy.deepcopy(self._policy)

    def set_autonomy_policy(self, policy: AutonomyPolicy | None) -> None:
        """Persist and apply the autonomy policy (or clear it).

        The policy is the authoritative autonomy configuration when present:
        :attr:`mode` is derived from its level, and its limits are enforced at
        execution time here and at plan time by the task manager.
        """
        if policy is not None and not isinstance(policy, AutonomyPolicy):
            raise TypeError("policy must be an AutonomyPolicy or None")
        with self._lock:
            self._policy = copy.deepcopy(policy)
            if self._store is not None:
                try:
                    if policy is None:
                        self._store.clear_policy()
                    else:
                        self._store.save_policy(policy_to_dict(policy))
                except Exception:
                    # The in-memory restriction stays applied for this process;
                    # a persistence failure must never silently loosen it.
                    log.exception("autonomy policy could not be persisted")

    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self) -> None:
        with self._lock:
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    # -- grants ----------------------------------------------------------

    def add_grant(self, grant: PermissionGrant) -> PermissionGrant:
        with self._lock:
            stored = copy.deepcopy(grant)
            stored.resource = canonicalize_resource(stored.resource)
            stored.resource_is_canonical = True
            self._grants[stored.grant_id] = stored
            self._save_grant(stored)
            return copy.deepcopy(stored)

    def revoke_grant(self, grant_id: str) -> bool:
        with self._lock:
            grant = self._grants.get(grant_id)
            if grant is None:
                return False
            grant.revoked = True
            self._save_grant(grant)
            return True

    def list_grants(self) -> list[PermissionGrant]:
        with self._lock:
            return [copy.deepcopy(grant) for grant in self._grants.values()]

    def _find_grant(
        self,
        capability_id: str,
        resource: str,
        *,
        action: str = "",
        scope: str = "",
        args: dict[str, Any] | None = None,
    ) -> PermissionGrant | None:
        now = datetime.now(UTC)
        for grant in self._grants.values():
            if grant.is_active(now) and grant.matches(
                capability_id, resource, action=action, scope=scope, args=args
            ):
                return grant
        return None

    @staticmethod
    def _approval_binding_violation(
        approval: ApprovalRequest,
        *,
        capability_id: str,
        resource: str,
        action: str,
        scope: str,
        args_hash: str,
        task_id: str | None,
        step_id: str | None,
    ) -> bool:
        """Return True unless the approval matches this exact request context."""
        return any(
            (
                approval.capability_id != capability_id,
                approval.resource != resource,
                approval.action != action,
                approval.scope != scope,
                approval.args_hash != args_hash,
                approval.task_id != task_id,
                approval.step_id != step_id,
            )
        )

    # -- approvals -------------------------------------------------------

    def request_approval(
        self,
        *,
        capability_id: str,
        action: str = "",
        resource: str = "",
        scope: str = "",
        task_id: str | None = None,
        step_id: str | None = None,
        args: dict[str, Any] | None = None,
        risk: str = "medium",
        ttl_seconds: int | None = 300,
        persistent: bool = False,
        one_time: bool = True,
    ) -> ApprovalRequest:
        resource = canonicalize_resource(resource)
        canonical_args = json.dumps(
            args or {}, sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")
        args_hash = hashlib.sha256(canonical_args).hexdigest()
        expires_at = None
        if ttl_seconds is not None:
            expires_at = (datetime.now(UTC) + timedelta(seconds=ttl_seconds)).isoformat()
        approval = ApprovalRequest(
            capability_id=capability_id,
            action=action or capability_id,
            resource=resource,
            scope=scope,
            task_id=task_id,
            step_id=step_id,
            args_hash=args_hash,
            autonomy_mode=self._mode,
            risk=risk,
            expires_at=expires_at,
            persistent=persistent,
            one_time=one_time,
        )
        with self._lock:
            self._approvals[approval.approval_id] = copy.deepcopy(approval)
        self._save_approval(approval)
        self._audit_decision(
            capability_id=capability_id,
            action=action or capability_id,
            resource=resource,
            mode=self._mode.value,
            decision=PermissionDecision.REQUIRE_APPROVAL,
            rationale_code="approval_requested",
            task_id=task_id,
            step_id=step_id,
        )
        return copy.deepcopy(approval)

    def approve(
        self,
        approval_id: str,
        *,
        approver: str = "user",
        persistent: bool | None = None,
        ttl_seconds: int | None = None,
    ) -> ApprovalRequest:
        with self._lock:
            approval = self._approvals.get(approval_id)
            if approval is None:
                raise KeyError(f"approval not found: {approval_id}")
            if approval.is_expired():
                approval.status = ApprovalStatus.EXPIRED
                self._save_approval(approval)
                raise ValueError("approval expired")
            approval.status = ApprovalStatus.APPROVED
            approval.approver = approver
            approval.decided_at = datetime.now(UTC).isoformat()
            if persistent is not None:
                approval.persistent = persistent
            if ttl_seconds is not None and approval.expires_at is not None:
                approval.expires_at = (
                    datetime.now(UTC) + timedelta(seconds=ttl_seconds)
                ).isoformat()
            # If approved as persistent, create a grant.
            if approval.persistent and approval.task_id is None and approval.step_id is None:
                grant = PermissionGrant(
                    capability_id=approval.capability_id,
                    action=approval.action,
                    resource=approval.resource,
                    resource_is_canonical=True,
                    scope=approval.scope,
                    persistent=True,
                    expires_at=approval.expires_at,
                )
                self._grants[grant.grant_id] = grant
                self._save_grant(grant)
            self._save_approval(approval)
            return copy.deepcopy(approval)

    def deny(
        self, approval_id: str, *, approver: str = "user", rationale: str = "user_denied"
    ) -> ApprovalRequest:
        with self._lock:
            approval = self._approvals.get(approval_id)
            if approval is None:
                raise KeyError(f"approval not found: {approval_id}")
            approval.status = ApprovalStatus.DENIED
            approval.approver = approver
            approval.decided_at = datetime.now(UTC).isoformat()
            approval.rationale = rationale
            self._save_approval(approval)
            return copy.deepcopy(approval)

    def revoke_approval(self, approval_id: str) -> bool:
        with self._lock:
            approval = self._approvals.get(approval_id)
            if approval is None:
                return False
            approval.status = ApprovalStatus.REVOKED
            self._save_approval(approval)
            return True

    def get_approval(self, approval_id: str) -> ApprovalRequest:
        with self._lock:
            approval = self._approvals.get(approval_id)
            if approval is None:
                raise KeyError(f"approval not found: {approval_id}")
            return copy.deepcopy(approval)

    def list_approvals(self) -> list[ApprovalRequest]:
        with self._lock:
            return [copy.deepcopy(approval) for approval in self._approvals.values()]

    # -- decision --------------------------------------------------------

    def decide(
        self,
        capability_id: str,
        resource: str = "",
        *,
        action: str = "",
        scope: str = "",
        risk: str = "medium",
        task_id: str | None = None,
        step_id: str | None = None,
        args: dict[str, Any] | None = None,
        approval_id: str | None = None,
        idempotency: str = "non_idempotent",
        mode: AutonomyMode | str | None = None,
        autonomy_mode: AutonomyMode | str | None = None,
    ) -> PolicyDecision:
        resource = canonicalize_resource(resource)
        with self._lock:
            effective_mode = mode if mode is not None else autonomy_mode
            if effective_mode is None:
                effective_mode = self._mode
            if isinstance(effective_mode, str):
                effective_mode = AutonomyMode(effective_mode)
            # A caller-supplied mode may tighten policy but never weaken the
            # configured restriction. "Autonomy never grants permission".
            if self._mode is AutonomyMode.RESTRICTED:
                effective_mode = AutonomyMode.RESTRICTED
            if self._paused:
                decision = PolicyDecision(
                    PermissionDecision.DENY,
                    rationale_code="emergency_paused",
                    details="emergency pause active",
                )
                self._audit_decision(
                    capability_id,
                    action or capability_id,
                    resource,
                    effective_mode.value,
                    PermissionDecision.DENY,
                    "emergency_paused",
                    task_id,
                    step_id,
                )
                return decision

            policy_decision = self._policy_gate(
                self._policy,
                capability_id,
                approval_id=approval_id,
            )
            if policy_decision is not None:
                self._audit_decision(
                    capability_id,
                    action or capability_id,
                    resource,
                    effective_mode.value,
                    policy_decision.decision,
                    policy_decision.rationale_code,
                    task_id,
                    step_id,
                )
                return policy_decision

            effective_action = action or capability_id
            canonical_args = json.dumps(
                args or {}, sort_keys=True, separators=(",", ":"), default=str
            ).encode("utf-8")
            args_hash = hashlib.sha256(canonical_args).hexdigest()

            # Only unscoped read-only capabilities are allowed by default.
            if idempotency == "read_only" and not scope:
                grant = self._find_grant(
                    capability_id, resource, action=effective_action, scope=scope, args=args
                )
                decision = PolicyDecision(
                    PermissionDecision.ALLOW,
                    rationale_code="read_only_allowed",
                    grant_id=None if grant is None else grant.grant_id,
                )
                self._audit_decision(
                    capability_id,
                    effective_action,
                    resource,
                    effective_mode.value,
                    PermissionDecision.ALLOW,
                    "read_only_allowed",
                    task_id,
                    step_id,
                )
                return decision

            # Check grants.
            grant = self._find_grant(
                capability_id, resource, action=effective_action, scope=scope, args=args
            )
            if grant is not None:
                decision = PolicyDecision(
                    PermissionDecision.ALLOW,
                    rationale_code="grant_matched",
                    grant_id=grant.grant_id,
                )
                self._audit_decision(
                    capability_id,
                    effective_action,
                    resource,
                    effective_mode.value,
                    PermissionDecision.ALLOW,
                    "grant_matched",
                    task_id,
                    step_id,
                )
                return decision

            # Check approval.
            approval = None
            if approval_id is not None:
                approval = self._approvals.get(approval_id)
            else:
                # Find a matching approved, unexpired, unconsumed approval.
                for ap in self._approvals.values():
                    if (
                        ap.capability_id == capability_id
                        and ap.resource == resource
                        and ap.action == effective_action
                        and ap.scope == scope
                        and ap.args_hash == args_hash
                        and ap.task_id == task_id
                        and ap.step_id == step_id
                        and ap.status is ApprovalStatus.APPROVED
                        and not ap.is_expired()
                    ):
                        approval = ap
                        break

            if approval is not None:
                if approval.is_expired():
                    approval.status = ApprovalStatus.EXPIRED
                    self._save_approval(approval)
                elif (
                    approval.status is ApprovalStatus.APPROVED
                    and not self._approval_binding_violation(
                        approval,
                        capability_id=capability_id,
                        resource=resource,
                        action=effective_action,
                        scope=scope,
                        args_hash=args_hash,
                        task_id=task_id,
                        step_id=step_id,
                    )
                    and approval.task_id == task_id
                    and approval.step_id == step_id
                ):
                    # One-time consumption.
                    if approval.one_time:
                        approval.status = ApprovalStatus.CONSUMED
                        self._save_approval(approval)
                    decision = PolicyDecision(
                        PermissionDecision.ALLOW,
                        rationale_code="approval_granted",
                        approval_id=approval.approval_id,
                    )
                    self._audit_decision(
                        capability_id,
                        effective_action,
                        resource,
                        effective_mode.value,
                        PermissionDecision.ALLOW,
                        "approval_granted",
                        task_id,
                        step_id,
                    )
                    return decision

            # No grant/approval.
            if approval_id is not None:
                # An explicitly supplied ID must resolve to a valid, matching
                # approval. Missing IDs must never fall through to a weaker
                # autonomy-mode decision.
                decision = PolicyDecision(
                    PermissionDecision.DENY,
                    rationale_code="approval_invalid",
                    approval_id=approval_id,
                    details=(
                        "approval not found, expired, not approved, or request binding mismatch"
                    ),
                )
                self._audit_decision(
                    capability_id,
                    action or capability_id,
                    resource,
                    effective_mode.value,
                    PermissionDecision.DENY,
                    "approval_invalid",
                    task_id,
                    step_id,
                )
                return decision

            # Mode-based.
            if effective_mode is AutonomyMode.RESTRICTED:
                decision = PolicyDecision(
                    PermissionDecision.DENY,
                    rationale_code="restricted_mode",
                    details="restricted mode denies side effects",
                )
            elif effective_mode is AutonomyMode.INDEPENDENT:
                decision = PolicyDecision(
                    PermissionDecision.DENY,
                    rationale_code="missing_grant",
                    details="independent mode requires an explicit grant",
                )
            else:
                decision = PolicyDecision(
                    PermissionDecision.REQUIRE_APPROVAL,
                    rationale_code="approval_required",
                    details="approval required",
                )

            self._audit_decision(
                capability_id,
                action or capability_id,
                resource,
                effective_mode.value,
                decision.decision,
                decision.rationale_code,
                task_id,
                step_id,
            )
            return decision

    @staticmethod
    def _policy_gate(
        policy: AutonomyPolicy | None,
        capability_id: str,
        *,
        approval_id: str | None,
    ) -> PolicyDecision | None:
        """Apply execution-time policy constraints, or return None to continue.

        Approval-required capabilities and manual mode ask for an approval
        rather than denying outright; once an approval id is supplied the normal
        binding validation decides. Quiet hours and other level limits deny.
        """
        if policy is None:
            return None
        if capability_id in policy.approval_required_capabilities and approval_id is None:
            return PolicyDecision(
                PermissionDecision.REQUIRE_APPROVAL,
                rationale_code="autonomy_policy_approval",
                details="capability requires explicit approval by policy",
            )
        allowed, reason = evaluate_autonomy(
            policy, capability_id, task_budget=1, has_approval=approval_id is not None
        )
        if allowed:
            return None
        if policy.level is AutonomyLevel.MANUAL:
            if approval_id is not None:
                return None
            return PolicyDecision(
                PermissionDecision.REQUIRE_APPROVAL,
                rationale_code="autonomy_policy_manual",
                details=reason,
            )
        return PolicyDecision(
            PermissionDecision.DENY,
            rationale_code="autonomy_policy_denied",
            details=reason,
        )

    # -- audit -----------------------------------------------------------

    def audit_trail(self) -> list[AuditRecord]:
        with self._lock:
            return copy.deepcopy(self._audit)

    def record_execution_event(
        self,
        *,
        capability_id: str,
        action: str,
        resource: str,
        task_id: str,
        step_id: str,
        args: dict[str, Any],
        outcome: str,
        error_code: str = "",
    ) -> AuditRecord:
        """Persist a capability lifecycle event without storing its payload."""
        canonical = canonicalize_resource(resource)
        try:
            encoded = json.dumps(args, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError):
            encoded = "<unserializable>"
        record = AuditRecord(
            actor="capability_executor",
            capability_id=capability_id,
            action=action,
            resource=canonical,
            mode=self._mode.value,
            decision="execution_event",
            rationale_code=outcome,
            task_id=task_id,
            step_id=step_id,
            outcome=outcome,
            redacted_payload={
                "args_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
                "error_code": error_code[:80],
            },
        )
        with self._lock:
            self._audit.append(record)
            if self._store is not None:
                try:
                    self._store.append_audit(record)
                except Exception:
                    self._on_persistence_failure("execution audit append")
        return copy.deepcopy(record)

    def _audit_decision(
        self,
        capability_id: str,
        action: str,
        resource: str,
        mode: str,
        decision: PermissionDecision,
        rationale_code: str,
        task_id: str | None,
        step_id: str | None,
    ) -> None:
        record = AuditRecord(
            actor="permission_gateway",
            capability_id=capability_id,
            action=action,
            resource=resource,
            mode=mode,
            decision=decision.value,
            rationale_code=rationale_code,
            task_id=task_id,
            step_id=step_id,
        )
        self._audit.append(record)
        if self._store is not None:
            try:
                self._store.append_audit(record)
            except Exception:
                self._on_persistence_failure("audit append")
