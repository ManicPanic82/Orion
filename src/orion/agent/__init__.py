"""Resident agent for Orion."""

from orion.agent.agent import ResidentAgent
from orion.agent.models import PlannedStep, VerificationResult
from orion.agent.planner import MockPlanner, Planner
from orion.agent.planner_model import (
    InvalidIdempotencyError,
    InvalidInputError,
    ModelPlanner,
    ModelPlannerError,
    PlanCancelledError,
    PlanGenerationError,
    PlannerUnavailableError,
    PlanParseError,
    PlanValidationError,
    UnknownCapabilityError,
)

__all__ = [
    "InvalidIdempotencyError",
    "InvalidInputError",
    "MockPlanner",
    "ModelPlanner",
    "ModelPlannerError",
    "PlanCancelledError",
    "PlanGenerationError",
    "PlanParseError",
    "PlanValidationError",
    "Planner",
    "PlannedStep",
    "PlannerUnavailableError",
    "ResidentAgent",
    "UnknownCapabilityError",
    "VerificationResult",
]
# Aliases
OrionAgent = ResidentAgent
Agent = ResidentAgent
