"""Capability contracts for Orion."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from orion.capabilities.validation import schema_problems


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IdempotencyClass(StrEnum):
    READ_ONLY = "read_only"
    IDEMPOTENT = "idempotent"
    NON_IDEMPOTENT = "non_idempotent"


@dataclass(slots=True)
class Capability:
    """Trusted capability declaration.

    ``handler`` and ``plan_preparer`` are application code, never planner/model
    input. ``approval_args`` optionally maps validated step input to the exact
    payload hashed into a gateway approval; this lets a capability bind a
    canonical, resolved request (for example a process launch context) rather
    than the raw planner input.

    ``self_authorizing`` is a narrow, trusted opt-in for capabilities whose
    handler already performs the single Permission Gateway decision inside its
    own hardened boundary (for example the automation executor). Such a
    capability still has its input/resources validated and its lifecycle
    recorded by :class:`~orion.capabilities.executor.CapabilityExecutor`, but
    the executor does not create a second, competing decision. A planner can
    never set this flag.
    """

    capability_id: str
    version: str = "1"
    name: str = ""
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    required_scopes: list[str] = field(default_factory=list)
    resource_fields: list[str] = field(default_factory=list)
    risk: RiskLevel = RiskLevel.LOW
    timeout_s: float = 30.0
    supports_cancellation: bool = True
    idempotency: IdempotencyClass = IdempotencyClass.NON_IDEMPOTENT
    handler: Callable[..., Any] | None = None
    plan_preparer: Callable[[dict[str, Any]], tuple[dict[str, Any], str]] | None = None
    approval_args: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    self_authorizing: bool = False
    available: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.idempotency, str):
            self.idempotency = IdempotencyClass(self.idempotency)
        if isinstance(self.risk, str):
            self.risk = RiskLevel(self.risk)
        if not isinstance(self.self_authorizing, bool):
            raise ValueError("self_authorizing must be a boolean")
        if self.approval_args is not None and not callable(self.approval_args):
            raise ValueError("approval_args must be callable")
        if not self.capability_id.strip():
            raise ValueError("capability_id must not be empty")
        if not isinstance(self.required_scopes, list):
            raise ValueError("required_scopes must be a list of strings")
        if any(not isinstance(scope, str) or not scope.strip() for scope in self.required_scopes):
            raise ValueError("required_scopes must contain non-empty strings")
        if not isinstance(self.resource_fields, list):
            raise ValueError("resource_fields must be a list of strings")
        if any(
            not isinstance(field_name, str) or not field_name.strip()
            for field_name in self.resource_fields
        ):
            raise ValueError("resource_fields must contain non-empty strings")
        if len(set(self.resource_fields)) != len(self.resource_fields):
            raise ValueError("resource_fields must not contain duplicates")
        if "*" in self.resource_fields and self.resource_fields != ["*"]:
            raise ValueError("global resource selector '*' must be declared alone")
        if self.idempotency is not IdempotencyClass.READ_ONLY and not self.resource_fields:
            raise ValueError(
                "side-effecting capabilities must declare resource_fields or explicit ['*']"
            )
        for label, schema in (
            ("input_schema", self.input_schema),
            ("output_schema", self.output_schema),
        ):
            problems = schema_problems(schema)
            if problems:
                raise ValueError(f"{label}: " + "; ".join(problems))

    def as_dict(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "version": self.version,
            "name": self.name or self.capability_id,
            "description": self.description,
            "required_scopes": list(self.required_scopes),
            "resource_fields": list(self.resource_fields),
            "risk": self.risk.value,
            "timeout_s": self.timeout_s,
            "supports_cancellation": self.supports_cancellation,
            "idempotency": self.idempotency.value,
            "self_authorizing": self.self_authorizing,
            "available": self.available,
        }
