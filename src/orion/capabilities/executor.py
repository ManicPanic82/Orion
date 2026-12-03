"""Capability executor for Orion."""

from __future__ import annotations

import inspect
import os
import threading
from pathlib import Path
from typing import Any

from orion.capabilities.permissions import PermissionDecision, PermissionGateway
from orion.capabilities.registry import CapabilityRegistry
from orion.capabilities.validation import validate_capability_input, validate_capability_output

_RESOURCE_ARGUMENT_KEYS = frozenset(
    {
        "resource",
        "path",
        "file_path",
        "target",
        "source",
        "destination",
        "directory",
        "working_dir",
        "cwd",
        "filename",
        "file",
        "paths",
        "files",
        "source_path",
        "destination_path",
        "input_path",
        "output_path",
        "input_file",
        "output_file",
        "input_dir",
        "output_dir",
        "folder",
        "root",
        "project_root",
        "working_directory",
        "url",
        "uri",
        "endpoint",
        "host",
        "device",
        "window",
        "process",
        "executable",
    }
)


def _request_resources(value: Any, resource_fields: list[str]) -> list[str]:
    """Resolve every resource from capability-declared argument fields.

    Recognized resource-like keys that are not declared by the capability fail
    closed. This prevents a handler from smuggling a second path through an
    argument that the permission layer did not inspect.
    """
    declared = {field_name.lower() for field_name in resource_fields}
    global_resources = declared == {"*"}
    if global_resources:
        declared.clear()
    resources: set[str] = set()
    found_fields: set[str] = set()

    def visit(item: Any, prefix: str = "") -> None:
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    continue
                field_path = f"{prefix}.{key.lower()}" if prefix else key.lower()
                has_declared_child = any(
                    field_name.startswith(field_path + ".") for field_name in declared
                )
                if (
                    key.lower() in _RESOURCE_ARGUMENT_KEYS
                    and field_path not in declared
                    and not has_declared_child
                    and not global_resources
                ):
                    raise ValueError(f"resource field {field_path!r} is not declared by capability")
                if field_path in declared or (
                    global_resources and key.lower() in _RESOURCE_ARGUMENT_KEYS
                ):
                    values = child if isinstance(child, (list, tuple)) else [child]
                    extracted = [
                        str(candidate).strip()
                        for candidate in values
                        if isinstance(candidate, (str, int, float)) and str(candidate).strip()
                    ]
                    if not extracted:
                        raise ValueError(f"declared resource field {field_path!r} is missing")
                    resources.update(extracted)
                    found_fields.add(field_path)
                visit(child, field_path)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child, prefix)

    visit(value)
    missing = declared - found_fields
    if missing:
        raise ValueError(f"declared resource fields are missing: {', '.join(sorted(missing))}")
    if global_resources:
        # A global capability must receive a global grant, never a narrower
        # grant accidentally matched against only one of its inputs.
        return ["*"]
    return sorted(resources) or [""]


class CapabilityExecutor:
    def __init__(
        self,
        registry: CapabilityRegistry,
        permission_gateway: PermissionGateway | None = None,
        *,
        allowed_executables: set[str] | None = None,
    ) -> None:
        self.registry = registry
        self.permission_gateway = permission_gateway
        configured_executables = frozenset(str(item) for item in (allowed_executables or set()))
        self._allowed_executables = configured_executables
        self._resolved_executables: dict[str, str] = {}
        for configured in configured_executables:
            resolved = self._resolve_executable(configured)
            if resolved is not None:
                self._resolved_executables[os.path.normcase(configured)] = resolved

    def _resolve_executable(self, configured: str) -> str | None:
        """Resolve a configured executable path, returning None if not found or invalid."""
        candidate = Path(configured)
        try:
            if candidate.is_absolute():
                resolved = candidate.resolve(strict=True)
            else:
                import shutil

                located = shutil.which(configured)
                if located is None:
                    return None
                resolved = Path(located).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not resolved.is_file():
            return None
        return str(resolved)

    def prepare_plan_approvals(self, step: Any) -> list[str]:
        """Create exact, one-time gateway approvals after a user approves a plan."""
        capability_id = getattr(step, "capability_id", "")
        capability = self.registry.get(capability_id)
        if not capability.available:
            raise ValueError(f"capability unavailable: {capability_id}")
        step_input = dict(getattr(step, "input", {}) or {})
        resources = _request_resources(step_input, capability.resource_fields)
        scopes = list(capability.required_scopes) or [str(getattr(step, "scope", "") or "")]
        gateway = self.permission_gateway

        # A capability may bind a canonical, resolved payload (for example a
        # process launch context) into the approval hash instead of the raw
        # planner input. The mapper is trusted application code.
        if capability.approval_args is not None:
            approval_payload = capability.approval_args(dict(step_input))
            if not isinstance(approval_payload, dict):
                raise ValueError("capability approval_args must return an object")
        else:
            approval_payload = step_input

        idempotency = capability.idempotency.value
        if capability.risk.value != "low" or any(resources):
            idempotency = "non_idempotent"
        if idempotency == "read_only" and not any(scopes):
            return []
        gateway = self.permission_gateway
        if gateway is None:
            raise ValueError("permission gateway unavailable")
        approval_ids: list[str] = []
        try:
            for scope in scopes:
                for resource in resources:
                    request = gateway.request_approval(
                        capability_id=capability_id,
                        action=capability_id,
                        resource=resource,
                        scope=scope,
                        task_id=getattr(step, "task_id", None),
                        step_id=getattr(step, "step_id", ""),
                        args=approval_payload,
                        risk=capability.risk.value,
                        ttl_seconds=300,
                        persistent=False,
                        one_time=True,
                    )
                    approval_ids.append(request.approval_id)
                    gateway.approve(request.approval_id, persistent=False)
            return approval_ids
        except Exception:
            for approval_id in approval_ids:
                gateway.revoke_approval(approval_id)
            raise

    def validate_plan_step(self, step: Any) -> Any:
        capability_id = getattr(step, "capability_id", "")
        capability = self.registry.get(capability_id)
        if not capability.available:
            raise ValueError(f"capability unavailable: {capability_id}")
        step_input = dict(getattr(step, "input", {}) or {})
        problems = validate_capability_input(capability.input_schema, step_input)
        if problems:
            raise ValueError("; ".join(problems))
        # For automation.execute, validate the executable against the allowlist
        # at plan time if an allowlist was configured. If no allowlist is set
        # (empty _resolved_executables), skip the check so that planning can
        # proceed without an allowlist; the gateway will still enforce it at
        # execution time.
        if capability_id == "automation.execute" and self._resolved_executables:
            executable = step_input.get("executable")
            if executable:
                normalized = os.path.normcase(str(executable))
                resolved = self._resolved_executables.get(normalized)
                if resolved is None:
                    raise ValueError("executable not allowlisted")
        _request_resources(step_input, capability.resource_fields)
        return capability

    def execute(self, step: Any, *, cancel_event: threading.Event | None = None) -> dict[str, Any]:
        capability_id = getattr(step, "capability_id", "")
        try:
            capability = self.registry.get(capability_id)
        except KeyError as exc:
            return {"success": False, "error": str(exc), "error_code": "unknown_capability"}

        if not capability.available:
            return {
                "success": False,
                "error": f"capability unavailable: {capability_id}",
                "error_code": "unavailable",
            }

        # Resolve request context from the structured step, never from the
        # planner's claimed idempotency value. Capability metadata is trusted
        # application configuration; step input is request data.
        step_input = dict(getattr(step, "input", {}) or {})
        try:
            resources = _request_resources(step_input, capability.resource_fields)
        except ValueError as exc:
            return {
                "success": False,
                "error": str(exc),
                "error_code": "resource_scope_missing",
            }
        scopes = list(capability.required_scopes) or [str(getattr(step, "scope", "") or "")]
        gateway = self.permission_gateway

        def record_execution(outcome: str, error_code: str = "") -> None:
            recorder = getattr(gateway, "record_execution_event", None)
            if callable(recorder):
                recorder(
                    capability_id=capability_id,
                    action=str(getattr(step, "action", "") or capability_id),
                    resource=resources[0] if resources else "",
                    task_id=str(getattr(step, "task_id", "") or ""),
                    step_id=str(getattr(step, "step_id", "") or ""),
                    args=step_input,
                    outcome=outcome,
                    error_code=error_code,
                )

        # Medium/high/critical risk requires a gateway decision even when
        # the operation is technically read-only. This prevents a sensitive
        # read from inheriting the unscoped read-only default.
        #
        # A self-authorizing capability performs that single decision inside
        # its own hardened handler. The executor must not consume the approval
        # first, or the handler's decision would fail closed.
        if capability.self_authorizing:
            if gateway is None:
                return {
                    "success": False,
                    "error": "permission gateway unavailable",
                    "error_code": "permission_unavailable",
                }
        else:
            permission_idempotency = capability.idempotency.value
            if capability.risk.value != "low" or any(resources):
                permission_idempotency = "non_idempotent"
            needs_permission = permission_idempotency != "read_only" or any(scopes)
            if needs_permission:
                if gateway is None:
                    return {
                        "success": False,
                        "error": "permission gateway unavailable",
                        "error_code": "permission_unavailable",
                    }
                approval_ids = list(getattr(step, "permission_approval_ids", []) or [])
                approval_index = 0
                for scope in scopes:
                    for resource in resources:
                        decision = gateway.decide(
                            capability_id,
                            resource=resource,
                            action=str(getattr(step, "action", "") or capability_id),
                            scope=scope,
                            risk=capability.risk.value,
                            task_id=getattr(step, "task_id", None),
                            step_id=getattr(step, "step_id", ""),
                            approval_id=(
                                approval_ids[approval_index]
                                if approval_index < len(approval_ids)
                                else None
                            ),
                            idempotency=permission_idempotency,
                            args=step_input,
                        )
                        approval_index += 1
                        if decision.decision is not PermissionDecision.ALLOW:
                            return {
                                "success": False,
                                "error": f"permission {decision.decision.value}",
                                "error_code": "permission_denied",
                            }

        if cancel_event is not None and cancel_event.is_set():
            record_execution("cancelled_before_start", "cancelled")
            return {"success": False, "error": "cancelled", "error_code": "cancelled"}

        record_execution("started")
        handler = capability.handler
        if handler is None:
            record_execution("failed", "handler_unavailable")
            return {
                "success": False,
                "error": "capability handler not configured",
                "error_code": "handler_unavailable",
            }

        timeout_s = self._resolve_timeout(
            step, capability.timeout_s, self_authorizing=capability.self_authorizing
        )
        outcome: dict[str, Any] = {}
        handler_kwargs = self._handler_kwargs(handler, step, cancel_event)

        def _run() -> None:
            try:
                outcome["output"] = handler(
                    dict(getattr(step, "input", {}) or {}), **handler_kwargs
                )
            except BaseException as exc:  # a worker thread must never lose its outcome
                outcome["error"] = exc

        # Handlers run on a bounded worker: a non-cooperating handler must not
        # stall the agent (and, through it, the UI) forever. Python cannot kill
        # a thread, so a timeout requests cancellation and reports honestly
        # that the handler may still be running.
        worker = threading.Thread(
            target=_run, name=f"orion-capability-{capability_id}", daemon=True
        )
        worker.start()
        if timeout_s is not None:
            worker.join(timeout=timeout_s)
        else:
            worker.join()
        if worker.is_alive():
            if cancel_event is not None and capability.supports_cancellation:
                cancel_event.set()
            record_execution("uncertain", "timeout")
            return {
                "success": False,
                "error": f"capability timed out after {timeout_s:g}s",
                "error_code": "timeout",
                "details": "handler may still be running; cancellation requested",
            }
        if "error" in outcome:
            exc = outcome["error"]
            error_code = getattr(exc, "error_code", "")
            if not isinstance(error_code, str) or not error_code:
                error_code = (
                    "permission_denied" if isinstance(exc, PermissionError) else "execution_failed"
                )
            record_execution("failed", error_code)
            return {
                "success": False,
                "error": str(exc),
                "error_code": error_code,
            }
        if "output" not in outcome:
            record_execution("failed", "execution_failed")
            return {
                "success": False,
                "error": "handler produced no result",
                "error_code": "execution_failed",
            }
        output = outcome["output"]
        # Evidence-based verification: if the capability declares an output
        # contract, validate the handler result before accepting success. A
        # handler that claims success with a malformed output is a failure,
        # never a verified success. Capabilities without a declared output
        # schema remain successful but are reported as unverified downstream.
        problems = validate_capability_output(capability.output_schema, output)
        if problems:
            record_execution("failed", "output_validation_failed")
            return {
                "success": False,
                "error": "capability output failed validation: " + "; ".join(problems),
                "error_code": "output_validation_failed",
                "output": output,
            }
        record_execution("succeeded")
        result: dict[str, Any] = {"success": True, "output": output, "error": None}
        if capability.output_schema:
            # Only claim verification when an output contract was declared and
            # the result was validated against it.
            result["verified"] = True
        return result

    @staticmethod
    def _handler_kwargs(
        handler: Any, step: Any, cancel_event: threading.Event | None
    ) -> dict[str, Any]:
        """Pass trusted step correlation to handlers that declare it.

        Existing handlers keep the ``(arguments, *, cancel_event=None)`` shape.
        A handler that also declares ``task_id``/``step_id`` receives the
        persisted step identity, which lets a self-authorizing capability bind
        its gateway approval to the same task/step.
        """
        kwargs: dict[str, Any] = {"cancel_event": cancel_event}
        try:
            parameters = inspect.signature(handler).parameters
        except (TypeError, ValueError):  # pragma: no cover - builtins/callables
            return kwargs
        if "task_id" in parameters:
            kwargs["task_id"] = str(getattr(step, "task_id", "") or "")
        if "step_id" in parameters:
            kwargs["step_id"] = str(getattr(step, "step_id", "") or "")
        return kwargs

    @staticmethod
    def _resolve_timeout(
        step: Any, capability_timeout: float, *, self_authorizing: bool = False
    ) -> float | None:
        """Return the effective timeout in seconds, or None to wait indefinitely.

        A capability declares the maximum execution time; a step may tighten
        it but never extend it. A self-authorizing handler owns its own bounded
        execution and cleanup, so the worker waits for the capability's full
        budget instead of racing the handler's termination grace.
        """
        if self_authorizing:
            if isinstance(capability_timeout, bool) or not isinstance(
                capability_timeout, (int, float)
            ):
                return None
            value = float(capability_timeout)
            return value if value > 0 else None
        values: list[float] = []
        for candidate in (getattr(step, "timeout_s", None), capability_timeout):
            if isinstance(candidate, bool) or not isinstance(candidate, (int, float)):
                continue
            value = float(candidate)
            if value > 0:
                values.append(value)
        return min(values) if values else None
