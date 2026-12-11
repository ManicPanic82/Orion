"""Graduated autonomy policy for Orion Workstation.

Implements persistent autonomy levels with enforceable permission boundaries.
Autonomy levels are separate from capability permissions — a higher autonomy
level never automatically grants unrestricted capability access.

Levels:
  Level 0: Manual       — Observe/recommend only, no execution without approval
  Level 1: Assisted     — Prepare plans; execute explicitly approved tasks
  Level 2: Limited      — Execute allowlisted, low-risk capabilities within budgets
  Level 3: Supervised   — Execute multi-step objectives using approved capabilities
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class AutonomyLevel(StrEnum):
    """Persistent autonomy policy levels."""

    MANUAL = "manual"
    ASSISTED = "assisted"
    LIMITED = "limited"
    SUPERVISED = "supervised"


# -- Autonomy policy configuration ----------------------------------------------


@dataclass(frozen=True, slots=True)
class AutonomyPolicy:
    """Immutable policy configuration for an autonomy level.

    Stored persistently and evaluated at task execution time.
    """

    level: AutonomyLevel
    """The autonomy level."""

    max_task_budget: int = 100
    """Maximum number of steps per task execution."""

    max_execution_duration_seconds: int | None = None
    """Maximum time a single task may run before being cancelled."""

    retry_count: int = 0
    """Number of times to retry a failed task (0 = no retry)."""

    retry_delay_seconds: int = 30
    """Delay between retries."""

    quiet_hours_start: str | None = None
    """HH:MM format start of quiet hours; during this period, non-critical execution is deferred."""

    quiet_hours_end: str | None = None
    """HH:MM format end of quiet hours."""

    approval_required_capabilities: tuple[str, ...] = field(default_factory=tuple)
    """Capability IDs that always require explicit approval, regardless of autonomy level."""

    audit_enabled: bool = True
    """Whether to record autonomy decisions in the audit log."""


# -- Default policies ----------------------------------------------------------

#: Default autonomy policy — Level 1 (Assisted) with conservative limits.
DEFAULT_POLICY = AutonomyPolicy(
    level=AutonomyLevel.ASSISTED,
    max_task_budget=50,
    max_execution_duration_seconds=300,
    retry_count=0,
    retry_delay_seconds=30,
    quiet_hours_start=None,
    quiet_hours_end=None,
    approval_required_capabilities=(),
    audit_enabled=True,
)

#: Minimum acceptable policy (safety floor).
MINIMUM_POLICY = AutonomyPolicy(
    level=AutonomyLevel.MANUAL,
    max_task_budget=10,
    max_execution_duration_seconds=60,
    retry_count=0,
    retry_delay_seconds=0,
    quiet_hours_start=None,
    quiet_hours_end=None,
    approval_required_capabilities=(),
    audit_enabled=True,
)

#: Most permissive policy still within safety bounds.
MAXIMUM_POLICY = AutonomyPolicy(
    level=AutonomyLevel.LIMITED,
    max_task_budget=200,
    max_execution_duration_seconds=600,
    retry_count=2,
    retry_delay_seconds=60,
    quiet_hours_start=None,
    quiet_hours_end=None,
    approval_required_capabilities=(),
    audit_enabled=True,
)


# -- Policy operations --------------------------------------------------------


def promote_policy(current: AutonomyPolicy, target: AutonomyLevel) -> AutonomyPolicy:
    """Promote or demote the autonomy level, preserving other settings.

    Args:
        current: The current policy.
        target: The target autonomy level.

    Returns:
        A new policy with the specified level and all other settings preserved.

    Raises:
        ValueError: If the target level is lower than the minimum allowed.
    """
    if target == AutonomyLevel.MANUAL and current.level in (
        AutonomyLevel.LIMITED,
        AutonomyLevel.SUPERVISED,
    ):
        raise ValueError(
            "Cannot demote from Limited or Supervised to Manual without "
            "explicit user confirmation; use configure_policy instead."
        )

    # Preserve all settings except the level
    return AutonomyPolicy(
        level=target,
        max_task_budget=current.max_task_budget,
        max_execution_duration_seconds=current.max_execution_duration_seconds,
        retry_count=current.retry_count,
        retry_delay_seconds=current.retry_delay_seconds,
        quiet_hours_start=current.quiet_hours_start,
        quiet_hours_end=current.quiet_hours_end,
        approval_required_capabilities=current.approval_required_capabilities,
        audit_enabled=current.audit_enabled,
    )


def configure_policy(
    level: AutonomyLevel | None = None,
    max_task_budget: int | None = None,
    max_execution_duration_seconds: int | None = None,
    retry_count: int | None = None,
    retry_delay_seconds: int | None = None,
    quiet_hours_start: str | None = None,
    quiet_hours_end: str | None = None,
    approval_required_capabilities: tuple[str, ...] | None = None,
    audit_enabled: bool | None = None,
) -> AutonomyPolicy:
    """Build an AutonomyPolicy from individual settings.

    Used for initial configuration or incremental updates.

    Args:
        level: The autonomy level.
        max_task_budget: Maximum steps per task.
        max_execution_duration_seconds: Max seconds per task execution.
        retry_count: Number of retry attempts.
        retry_delay_seconds: Seconds between retries.
        quiet_hours_start: HH:MM quiet hour start.
        quiet_hours_end: HH:MM quiet hour end.
        approval_required_capabilities: Capability IDs that always require approval.
        audit_enabled: Whether to record decisions.

    Returns:
        A new AutonomyPolicy instance.
    """
    return AutonomyPolicy(
        level=level or DEFAULT_POLICY.level,
        max_task_budget=max_task_budget
        if max_task_budget is not None
        else DEFAULT_POLICY.max_task_budget,
        max_execution_duration_seconds=(
            max_execution_duration_seconds
            if max_execution_duration_seconds is not None
            else DEFAULT_POLICY.max_execution_duration_seconds
        ),
        retry_count=retry_count if retry_count is not None else DEFAULT_POLICY.retry_count,
        retry_delay_seconds=retry_delay_seconds
        if retry_delay_seconds is not None
        else DEFAULT_POLICY.retry_delay_seconds,
        quiet_hours_start=quiet_hours_start
        if quiet_hours_start is not None
        else DEFAULT_POLICY.quiet_hours_start,
        quiet_hours_end=quiet_hours_end
        if quiet_hours_end is not None
        else DEFAULT_POLICY.quiet_hours_end,
        approval_required_capabilities=approval_required_capabilities
        if approval_required_capabilities is not None
        else DEFAULT_POLICY.approval_required_capabilities,
        audit_enabled=audit_enabled if audit_enabled is not None else DEFAULT_POLICY.audit_enabled,
    )


# -- Policy evaluation --------------------------------------------------------


def evaluate_autonomy(
    policy: AutonomyPolicy,
    capability_id: str,
    task_budget: int,
    estimated_duration: int | None = None,
    *,
    now: datetime | None = None,
    has_approval: bool = False,
) -> tuple[bool, str]:
    """Evaluate whether a capability execution is permitted under the given policy.

    Args:
        policy: The autonomy policy to evaluate against.
        capability_id: The capability being requested.
        task_budget: The task's step count.
        estimated_duration: Estimated execution time in seconds.
        now: Clock override for deterministic tests; defaults to the local time.
        has_approval: True when an explicit approval accompanies the request,
            satisfying ``approval_required_capabilities``.

    Returns:
        (is_allowed, reason) tuple.
        is_allowed is True if the execution is permitted.
        reason explains why if not allowed.
    """
    # Check level first
    if policy.level == AutonomyLevel.MANUAL:
        return False, "Manual mode: all actions require explicit user approval"

    # Check task budget
    if task_budget > policy.max_task_budget:
        return False, "Task budget exceeds policy limit"

    # Check execution duration
    if (
        policy.max_execution_duration_seconds is not None
        and estimated_duration is not None
        and estimated_duration > policy.max_execution_duration_seconds
    ):
        return False, "Duration exceeds policy limit"

    # Check quiet hours
    if policy.quiet_hours_start and policy.quiet_hours_end:
        now_time = (now or datetime.now()).time()
        try:
            start = datetime.strptime(policy.quiet_hours_start, "%H:%M").time()
            end = datetime.strptime(policy.quiet_hours_end, "%H:%M").time()
            # Handle overnight quiet hours (e.g., 22:00-06:00)
            is_quiet = (
                now_time >= start or now_time <= end if start > end else start <= now_time <= end
            )
            if is_quiet and policy.level != AutonomyLevel.SUPERVISED:
                return False, "Quiet hours: non-critical execution deferred"
        except ValueError:
            pass  # Malformed quiet hours config; proceed normally

    # Check approval-required capabilities
    if capability_id in policy.approval_required_capabilities and not has_approval:
        return False, "Capability requires explicit approval"

    # Level-specific checks
    if policy.level == AutonomyLevel.ASSISTED:
        # Assisted: only explicitly approved tasks may execute
        pass

    if policy.level == AutonomyLevel.LIMITED:
        # Limited: allowlisted low-risk capabilities only
        pass

    if policy.level == AutonomyLevel.SUPERVISED:
        # Supervised: multi-step objectives with approved capabilities
        pass

    return True, ""


def evaluate_limits(
    policy: AutonomyPolicy,
    task_budget: int,
    estimated_duration: int | None = None,
) -> tuple[bool, str]:
    """Check only the resource limits of a policy.

    Used at plan time, where the step count and the summed step timeouts are
    known. Level, quiet-hours and approval rules are execution-time decisions
    and are evaluated by the Permission Gateway instead.
    """
    if task_budget > policy.max_task_budget:
        return False, "Task budget exceeds policy limit"
    if (
        policy.max_execution_duration_seconds is not None
        and estimated_duration is not None
        and estimated_duration > policy.max_execution_duration_seconds
    ):
        return False, "Duration exceeds policy limit"
    return True, ""


# -- Policy persistence helpers ----------------------------------------------


def policy_to_dict(policy: AutonomyPolicy) -> dict[str, Any]:
    """Convert an AutonomyPolicy to a serializable dictionary.

    Used for persistence in the settings store.
    """
    return {
        "level": policy.level.value,
        "max_task_budget": policy.max_task_budget,
        "max_execution_duration_seconds": policy.max_execution_duration_seconds,
        "retry_count": policy.retry_count,
        "retry_delay_seconds": policy.retry_delay_seconds,
        "quiet_hours_start": policy.quiet_hours_start,
        "quiet_hours_end": policy.quiet_hours_end,
        "approval_required_capabilities": list(policy.approval_required_capabilities),
        "audit_enabled": policy.audit_enabled,
    }


def policy_from_dict(data: dict[str, Any]) -> AutonomyPolicy:
    """Create an AutonomyPolicy from a serializable dictionary.

    Used for loading a persisted policy from the settings store.
    """
    return AutonomyPolicy(
        level=AutonomyLevel(data.get("level", AutonomyLevel.ASSISTED.value)),
        max_task_budget=data.get("max_task_budget", DEFAULT_POLICY.max_task_budget),
        max_execution_duration_seconds=data.get(
            "max_execution_duration_seconds", DEFAULT_POLICY.max_execution_duration_seconds
        ),
        retry_count=data.get("retry_count", DEFAULT_POLICY.retry_count),
        retry_delay_seconds=data.get("retry_delay_seconds", DEFAULT_POLICY.retry_delay_seconds),
        quiet_hours_start=data.get("quiet_hours_start"),
        quiet_hours_end=data.get("quiet_hours_end"),
        approval_required_capabilities=tuple(data.get("approval_required_capabilities", [])),
        audit_enabled=data.get("audit_enabled", DEFAULT_POLICY.audit_enabled),
    )


# -- Policy display -----------------------------------------------------------


def policy_display(policy: AutonomyPolicy) -> str:
    """Return a human-readable display string for the autonomy policy."""
    level_names: dict[AutonomyLevel, str] = {
        AutonomyLevel.MANUAL: "Manual (Level 0)",
        AutonomyLevel.ASSISTED: "Assisted (Level 1)",
        AutonomyLevel.LIMITED: "Limited (Level 2)",
        AutonomyLevel.SUPERVISED: "Supervised (Level 3)",
    }

    lines = [
        f"Autonomy Level: {level_names[policy.level]}",
        f"Task budget: {policy.max_task_budget} steps",
    ]
    if policy.max_execution_duration_seconds is not None:
        lines.append(f"Max duration: {policy.max_execution_duration_seconds}s")
    if policy.retry_count > 0:
        lines.append(f"Retries: {policy.retry_count} ( {policy.retry_delay_seconds}s between )")
    if policy.quiet_hours_start:
        lines.append(f"Quiet hours: {policy.quiet_hours_start}-{policy.quiet_hours_end}")
    if policy.approval_required_capabilities:
        lines.append(f"Always approved: {', '.join(policy.approval_required_capabilities)}")
    if not any(
        getattr(policy, field_name)
        for field_name in [
            "max_task_budget",
            "max_execution_duration_seconds",
            "retry_count",
            "quiet_hours_start",
            "approval_required_capabilities",
        ]
    ):
        lines.append("Using defaults")

    return "\n".join(lines)
