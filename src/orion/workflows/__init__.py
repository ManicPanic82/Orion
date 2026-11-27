"""Capability expansion workflows for Orion."""

from orion.workflows.manager import WorkflowManager
from orion.workflows.models import (
    Budget,
    DailyBriefing,
    Goal,
    Procedure,
    QuietHours,
    ReviewState,
    Schedule,
    Trigger,
    TriggerType,
    WorkflowAuthorization,
    WorkflowBlockReason,
    WorkflowBudgetExceeded,
    WorkflowDenied,
)

__all__ = [
    "Budget",
    "DailyBriefing",
    "Goal",
    "Procedure",
    "QuietHours",
    "ReviewState",
    "Schedule",
    "Trigger",
    "TriggerType",
    "WorkflowAuthorization",
    "WorkflowBlockReason",
    "WorkflowBudgetExceeded",
    "WorkflowDenied",
    "WorkflowManager",
]
# Aliases
WorkflowEngine = WorkflowManager
ProcedureManager = WorkflowManager
