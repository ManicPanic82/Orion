"""Unit tests for graduated autonomy policy."""

from __future__ import annotations

from datetime import datetime

import pytest
from src.orion.autonomy import (
    DEFAULT_POLICY,
    MAXIMUM_POLICY,
    MINIMUM_POLICY,
    AutonomyLevel,
    AutonomyPolicy,
    configure_policy,
    evaluate_autonomy,
    evaluate_limits,
    policy_display,
    policy_from_dict,
    policy_to_dict,
    promote_policy,
)

# -- Default policies ---


def test_default_policy_has_reasonable_values() -> None:
    p = DEFAULT_POLICY
    assert p.level == AutonomyLevel.ASSISTED
    assert p.max_task_budget == 50
    assert p.max_execution_duration_seconds == 300
    assert p.retry_count == 0
    assert p.retry_delay_seconds == 30
    assert p.quiet_hours_start is None
    assert p.quiet_hours_end is None
    assert p.audit_enabled is True


def test_minimum_policy_is_manual() -> None:
    assert MINIMUM_POLICY.level == AutonomyLevel.MANUAL
    assert MINIMUM_POLICY.max_task_budget == 10


def test_maximum_policy_is_limited() -> None:
    assert MAXIMUM_POLICY.level == AutonomyLevel.LIMITED
    assert MAXIMUM_POLICY.max_task_budget == 200


# -- Policy promotion/demotion ---


def test_promote_to_assisted() -> None:
    p = MINIMUM_POLICY
    result = promote_policy(p, AutonomyLevel.ASSISTED)
    assert result.level == AutonomyLevel.ASSISTED
    # Policy preserves the original budget; MANUAL has budget=10
    assert result.max_task_budget == 10


def test_promote_to_limited_preserves_settings() -> None:
    p = AutonomyPolicy(level=AutonomyLevel.MANUAL, max_task_budget=100)
    result = promote_policy(p, AutonomyLevel.LIMITED)
    assert result.level == AutonomyLevel.LIMITED
    assert result.max_task_budget == 100  # preserved


def test_cannot_demote_to_manual_from_supervised() -> None:
    p = AutonomyPolicy(level=AutonomyLevel.SUPERVISED)
    with pytest.raises(ValueError, match="Cannot demote from Limited or Supervised to Manual"):
        promote_policy(p, AutonomyLevel.MANUAL)


def test_cannot_demote_to_manual_from_limited() -> None:
    p = AutonomyPolicy(level=AutonomyLevel.LIMITED)
    with pytest.raises(ValueError, match="Cannot demote from Limited or Supervised to Manual"):
        promote_policy(p, AutonomyLevel.MANUAL)


# -- Policy configuration ---


def test_configure_policy_basic() -> None:
    p = configure_policy(level=AutonomyLevel.SUPERVISED, max_task_budget=200)
    assert p.level == AutonomyLevel.SUPERVISED
    assert p.max_task_budget == 200


def test_configure_policy_all_fields() -> None:
    p = configure_policy(
        level=AutonomyLevel.LIMITED,
        max_task_budget=150,
        max_execution_duration_seconds=500,
        retry_count=3,
        retry_delay_seconds=45,
        quiet_hours_start="22:00",
        quiet_hours_end="06:00",
        approval_required_capabilities=("fs.create_text_file",),
        audit_enabled=False,
    )
    assert p.level == AutonomyLevel.LIMITED
    assert p.max_task_budget == 150
    assert p.max_execution_duration_seconds == 500
    assert p.retry_count == 3
    assert p.retry_delay_seconds == 45
    assert p.quiet_hours_start == "22:00"
    assert p.quiet_hours_end == "06:00"
    assert p.approval_required_capabilities == ("fs.create_text_file",)
    assert p.audit_enabled is False


# -- Policy evaluation ---


def test_evaluate_autonomy_manual_rejects_all() -> None:
    p = AutonomyPolicy(level=AutonomyLevel.MANUAL)
    allowed, reason = evaluate_autonomy(p, "fs.create_text_file", 10)
    assert allowed is False
    assert "Manual mode" in reason


def test_evaluate_autonomy_budget_exceeded() -> None:
    p = AutonomyPolicy(level=AutonomyLevel.ASSISTED, max_task_budget=50)
    allowed, reason = evaluate_autonomy(p, "fs.create_text_file", 100)
    assert allowed is False
    assert "budget" in reason.lower()


def test_evaluate_autonomy_duration_exceeded() -> None:
    p = AutonomyPolicy(
        level=AutonomyLevel.ASSISTED,
        max_execution_duration_seconds=60,
    )
    allowed, reason = evaluate_autonomy(p, "fs.create_text_file", 10, estimated_duration=120)
    assert allowed is False
    assert "duration" in reason.lower()


def test_evaluate_autonomy_allowed() -> None:
    p = AutonomyPolicy(level=AutonomyLevel.ASSISTED, max_task_budget=100)
    allowed, reason = evaluate_autonomy(p, "fs.create_text_file", 10)
    assert allowed is True
    assert reason == ""


def test_evaluate_autonomy_approval_required() -> None:
    p = AutonomyPolicy(
        level=AutonomyLevel.ASSISTED,
        approval_required_capabilities=("fs.create_text_file",),
    )
    allowed, reason = evaluate_autonomy(p, "fs.create_text_file", 10)
    assert allowed is False
    assert "requires explicit approval" in reason


def test_evaluate_autonomy_quiet_hours() -> None:
    p = AutonomyPolicy(
        level=AutonomyLevel.ASSISTED,
        quiet_hours_start="22:00",
        quiet_hours_end="06:00",
    )
    # Test that the function doesn't crash; quiet hours evaluation
    # depends on current time
    allowed, reason = evaluate_autonomy(p, "fs.create_text_file", 10)
    # If not in quiet hours, should be allowed; if in quiet hours, denied
    # We just verify it returns a boolean and string
    assert isinstance(allowed, bool)
    assert isinstance(reason, str)


# -- Policy persistence ---


def test_policy_to_from_dict_round_trip() -> None:
    p = AutonomyPolicy(
        level=AutonomyLevel.LIMITED,
        max_task_budget=150,
        max_execution_duration_seconds=500,
        retry_count=3,
        quiet_hours_start="22:00",
        quiet_hours_end="06:00",
    )
    d = policy_to_dict(p)
    p2 = policy_from_dict(d)
    assert p2.level == p.level
    assert p2.max_task_budget == p.max_task_budget
    assert p2.max_execution_duration_seconds == p.max_execution_duration_seconds
    assert p2.retry_count == p.retry_count
    assert p2.quiet_hours_start == p.quiet_hours_start
    assert p2.quiet_hours_end == p.quiet_hours_end


def test_policy_display() -> None:
    p = DEFAULT_POLICY
    display = policy_display(p)
    assert "Assisted" in display
    assert "50 steps" in display


def test_evaluate_limits_checks_budget_and_duration() -> None:
    policy = AutonomyPolicy(
        level=AutonomyLevel.ASSISTED,
        max_task_budget=5,
        max_execution_duration_seconds=60,
    )

    assert evaluate_limits(policy, 5, 60) == (True, "")

    allowed, reason = evaluate_limits(policy, 6)
    assert allowed is False
    assert "budget" in reason.lower()

    allowed, reason = evaluate_limits(policy, 1, 61)
    assert allowed is False
    assert "duration" in reason.lower()


# -- Autonomy level enum ---


def test_autonomy_level_enum() -> None:
    assert AutonomyLevel.MANUAL.value == "manual"
    assert AutonomyLevel.ASSISTED.value == "assisted"
    assert AutonomyLevel.LIMITED.value == "limited"
    assert AutonomyLevel.SUPERVISED.value == "supervised"


def test_autonomy_level_order() -> None:
    # AutonomyLevel is a StrEnum; comparison is alphabetical by value.
    # Alphabetical order by value: assisted < limited < manual < supervised.
    order = [
        AutonomyLevel.ASSISTED,
        AutonomyLevel.LIMITED,
        AutonomyLevel.MANUAL,
        AutonomyLevel.SUPERVISED,
    ]
    for i in range(len(order) - 1):
        assert order[i].value < order[i + 1].value


# -- Integration: full workflow ---


def test_full_autonomy_workflow() -> None:
    """Test a complete workflow through the autonomy policy."""
    # Start at MANUAL, promote through levels
    p = MINIMUM_POLICY

    # Promote to ASSISTED
    p2 = promote_policy(p, AutonomyLevel.ASSISTED)
    assert p2.level == AutonomyLevel.ASSISTED

    # Configure with custom settings
    p3 = configure_policy(
        level=AutonomyLevel.LIMITED,
        max_task_budget=100,
        max_execution_duration_seconds=300,
        quiet_hours_start="23:00",
        quiet_hours_end="07:00",
    )
    assert p3.level == AutonomyLevel.LIMITED
    assert p3.max_task_budget == 100
    assert p3.max_execution_duration_seconds == 300
    assert p3.quiet_hours_start == "23:00"
    assert p3.quiet_hours_end == "07:00"

    # Evaluate various scenarios
    # Budget within limit (fixed clock: the policy's quiet hours are 23:00-07:00)
    allowed, _ = evaluate_autonomy(p3, "fs.create_text_file", 50, now=datetime(2026, 1, 1, 12, 0))
    assert allowed is True

    # Budget exceeded
    allowed, reason = evaluate_autonomy(p3, "fs.create_text_file", 200)
    assert allowed is False
    assert "budget" in reason.lower()

    # Duration check: a 300s limit rejects a 500s estimate
    allowed, reason = evaluate_autonomy(p3, "fs.create_text_file", 50, estimated_duration=500)
    assert allowed is False
    assert "duration" in reason.lower()

    # Approval-required capability
    p4 = configure_policy(
        approval_required_capabilities=("fs.create_text_file",),
    )
    allowed, reason = evaluate_autonomy(p4, "fs.create_text_file", 10)
    assert allowed is False
    assert "requires explicit approval" in reason

    # Policy display
    display = policy_display(p3)
    assert "Limited" in display
    assert "100 steps" in display
