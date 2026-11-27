"""Windows automation for Orion."""

from orion.automation.executor import AutomationExecutor
from orion.automation.models import (
    AutomationAudit,
    CommandProfile,
    ExecutionRequest,
    ExecutionResult,
    IdempotencyClass,
)
from orion.automation.wiring import AutomationConfig, AutomationService, create_automation_service
from orion.automation.workspace import (
    PathEscapeError,
    ensure_within_roots,
    is_within_roots,
    redact_text,
)

__all__ = [
    "AutomationAudit",
    "AutomationConfig",
    "AutomationExecutor",
    "AutomationService",
    "CommandProfile",
    "ExecutionRequest",
    "ExecutionResult",
    "IdempotencyClass",
    "PathEscapeError",
    "ensure_within_roots",
    "create_automation_service",
    "is_within_roots",
    "redact_text",
]
# Aliases
AutomationEngine = AutomationExecutor
