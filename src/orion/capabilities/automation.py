"""Process-execution capability bridged to the hardened automation executor.

This module is the integration boundary between the generic capability
pipeline and :class:`orion.automation.wiring.AutomationService`. It adds no new
execution path: every process run still goes through
:class:`orion.automation.executor.AutomationExecutor`, which performs the single
Permission Gateway decision and binds the canonical, resolved request into the
approval hash.

The capability is registered as ``self_authorizing`` because the automation
executor owns that decision. The capability layer still validates the input,
confines declared resources and records lifecycle events, but it does not
create a second, competing approval.

Known limitation: the approval hash includes the controlled child environment,
which is derived from the parent process environment. If the parent environment
changes between plan approval and execution, the gateway denies the run rather
than executing under an unapproved environment. This is fail-closed by design.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from orion.automation.models import ExecutionRequest, ExecutionResult, IdempotencyClass
from orion.automation.wiring import AutomationService
from orion.capabilities.models import Capability, RiskLevel
from orion.capabilities.models import IdempotencyClass as CapabilityIdempotency
from orion.capabilities.registry import CapabilityRegistry

__all__ = [
    "CAPABILITY_ID",
    "AutomationCapabilities",
    "AutomationCapabilityError",
    "AutomationExecutionCancelled",
    "AutomationExecutionFailed",
    "AutomationExecutionTimedOut",
]

CAPABILITY_ID = "automation.execute"

# A self-authorizing capability owns its own bounded execution and termination
# grace. The worker budget therefore covers the executor's full clamp
# (600 s) plus the five-second termination grace, so the capability worker
# never reports a false timeout while a confirmed kill is still settling.
_WORKER_BUDGET_S = 620.0

_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "executable": {"type": "string", "minLength": 1, "maxLength": 1024},
        "args": {
            "type": "array",
            "items": {"type": "string", "maxLength": 4096},
            "maxItems": 128,
        },
        "working_dir": {"type": "string", "minLength": 1, "maxLength": 4096},
        "env": {
            "type": "object",
            "additionalProperties": {"type": "string", "maxLength": 4096},
        },
        "timeout_s": {"type": "number", "minimum": 0.1, "maximum": 600},
        "output_cap": {"type": "integer", "minimum": 0, "maximum": 1048576},
    },
    "required": ["executable"],
    "additionalProperties": False,
}


class AutomationCapabilityError(RuntimeError):
    """Typed failure surfaced to the task engine with an honest error code."""

    error_code = "process_failed"


class AutomationExecutionCancelled(AutomationCapabilityError):
    error_code = "cancelled"


class AutomationExecutionTimedOut(AutomationCapabilityError):
    error_code = "process_timeout"


class AutomationExecutionFailed(AutomationCapabilityError):
    error_code = "process_failed"


class AutomationCapabilities:
    """Registers one ``automation.execute`` capability over an audited service."""

    def __init__(self, service: AutomationService) -> None:
        if not isinstance(service, AutomationService):
            raise TypeError("service must be an AutomationService")
        self._service = service

    # -- request construction -------------------------------------------

    def _build_request(
        self,
        arguments: dict[str, Any],
        *,
        task_id: str | None = None,
        request_id: str | None = None,
    ) -> ExecutionRequest:
        if not isinstance(arguments, dict):
            raise ValueError("automation input must be an object")
        executable = arguments.get("executable")
        if not isinstance(executable, str) or not executable.strip():
            raise ValueError("automation.execute requires a non-empty executable")
        args = arguments.get("args", [])
        if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
            raise ValueError("args must be a list of strings")
        env = arguments.get("env", {})
        if not isinstance(env, dict) or any(
            not isinstance(key, str) or not isinstance(value, str) for key, value in env.items()
        ):
            raise ValueError("env must be an object of string pairs")
        working_dir = arguments.get("working_dir")
        if working_dir is None:
            roots = self._service.approved_roots
            working_dir = roots[0] if roots else ""
        elif not isinstance(working_dir, str) or not working_dir:
            raise ValueError("working_dir must be non-empty text")
        timeout_s = arguments.get("timeout_s", self._service.default_timeout_s)
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError("timeout_s must be numeric")
        output_cap = arguments.get("output_cap", self._service.output_cap)
        if isinstance(output_cap, bool) or not isinstance(output_cap, int):
            raise ValueError("output_cap must be an integer")
        return ExecutionRequest(
            request_id=request_id or str(uuid4()),
            executable=executable,
            args=list(args),
            working_dir=working_dir,
            env=dict(env),
            timeout_s=float(timeout_s),
            output_cap=int(output_cap),
            task_id=task_id or None,
            idempotency=IdempotencyClass.NON_IDEMPOTENT,
        )

    def _preview(
        self, request: ExecutionRequest, working_dir: Any, resolved_executable: str
    ) -> str:
        lines = [
            f"Run process: {resolved_executable}",
            "Arguments: " + (repr(request.args) if request.args else "(none)"),
            f"Working directory: {working_dir}",
            f"Timeout: {request.timeout_s:g}s; output cap: {request.output_cap} bytes",
        ]
        if request.env:
            lines.append("Environment overrides: " + ", ".join(sorted(request.env)))
        return "\n".join(lines)[:12000]

    # -- capability hooks -----------------------------------------------

    def plan_preparer(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """Validate the requested launch at plan time and render a review preview."""
        request = self._build_request(arguments)
        working_dir, resolved_executable = self._service.executor.validate_request(request)
        return dict(arguments), self._preview(request, working_dir, resolved_executable)

    def approval_args(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return the canonical context hashed into the one-time approval."""
        request = self._build_request(arguments)
        return self._service.executor.build_approval_context(request)

    def execute(
        self,
        arguments: dict[str, Any],
        *,
        cancel_event: Any = None,
        task_id: str | None = None,
        step_id: str | None = None,
    ) -> dict[str, Any]:
        """Run one approved process; the automation executor gates it exactly once."""
        request = self._build_request(
            arguments,
            task_id=task_id or None,
            request_id=step_id or None,
        )
        result = self._service.execute(request, cancel_event=cancel_event)
        return self._result_payload(result)

    def _result_payload(self, result: ExecutionResult) -> dict[str, Any]:
        if result.cancelled:
            raise AutomationExecutionCancelled("process execution was cancelled")
        if result.timed_out:
            raise AutomationExecutionTimedOut("process execution timed out")
        if result.error:
            raise AutomationExecutionFailed(result.error)
        if result.exit_code not in (0, None):
            raise AutomationExecutionFailed(f"process exited with code {result.exit_code}")
        return {
            "request_id": result.request_id,
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "duration_s": result.duration_s,
            "termination_confirmed": result.termination_confirmed,
            "output_truncated": result.output_truncated,
        }

    # -- registration ----------------------------------------------------

    def register(self, registry: CapabilityRegistry) -> None:
        registry.register(
            Capability(
                capability_id=CAPABILITY_ID,
                name="Execute approved process",
                description=(
                    "Run one allowlisted executable with structured arguments inside an "
                    "approved workspace. Every run is authorised by the Permission "
                    "Gateway as a non-idempotent side effect and confined to a Windows "
                    "Job Object."
                ),
                input_schema=_INPUT_SCHEMA,
                required_scopes=[],
                resource_fields=["*"],
                risk=RiskLevel.HIGH,
                idempotency=CapabilityIdempotency.NON_IDEMPOTENT,
                timeout_s=_WORKER_BUDGET_S,
                supports_cancellation=True,
                handler=self.execute,
                plan_preparer=self.plan_preparer,
                approval_args=self.approval_args,
                self_authorizing=True,
            )
        )
