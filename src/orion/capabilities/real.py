"""Real, non-mock baseline capabilities.

These replace the former Phase 4 mock capability set. Pure operations are real
computations; diagnostic failure/wait capabilities are explicit test hooks and
are never presented as connected external systems. File writing is delegated to
the workspace-scoped filesystem capability so it stays confined and audited.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from orion.capabilities.desktop import DesktopCapabilities, WindowsNotificationSink
from orion.capabilities.filesystem import WorkspaceCapabilities
from orion.capabilities.models import Capability, IdempotencyClass, RiskLevel
from orion.capabilities.web import WebCapabilities

__all__ = ["register_real_capabilities"]


def echo_handler(inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
    return {"text": str(inp.get("text", ""))}


def sum_handler(inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
    values = inp.get("values", [])
    if not isinstance(values, list):
        raise ValueError("values must be a list of numbers")
    return {"total": sum(float(value) for value in values)}


def diagnostic_fail_handler(inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
    raise RuntimeError("diagnostic capability failure")


def bounded_wait_handler(inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
    ticks = int(inp.get("ticks", 10))
    for _ in range(max(0, min(ticks, 20))):
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("cancelled")
        time.sleep(0.05)
    return {"done": True}


def register_real_capabilities(
    registry: Any,
    *,
    allowed_roots: tuple[str, ...] | None = None,
    web_domain_policy: Any = None,
) -> None:
    """Register the production baseline capability set.

    ``web_domain_policy`` is an optional ``Callable[[str], bool]`` (for example
    :meth:`orion.config.providers.WebProviderConfig.permits`) applied to fetch
    targets, redirect hops, and search results.
    """
    registry.register(
        Capability(
            capability_id="echo",
            name="Echo",
            handler=echo_handler,
            idempotency=IdempotencyClass.READ_ONLY,
        )
    )
    registry.register(
        Capability(
            capability_id="sum",
            name="Sum",
            handler=sum_handler,
            idempotency=IdempotencyClass.READ_ONLY,
        )
    )
    registry.register(
        Capability(
            capability_id="fail",
            name="Diagnostic failure",
            handler=diagnostic_fail_handler,
            idempotency=IdempotencyClass.READ_ONLY,
        )
    )
    registry.register(
        Capability(
            capability_id="slow",
            name="Bounded wait",
            handler=bounded_wait_handler,
            idempotency=IdempotencyClass.READ_ONLY,
            timeout_s=1.0,
        )
    )
    roots = allowed_roots or ()
    if not roots:
        from orion.config.paths import app_data_dir

        default_root = app_data_dir() / "workspace"
        default_root.mkdir(parents=True, exist_ok=True)
        roots = (str(default_root),)
    filesystem = WorkspaceCapabilities(roots)

    def write_handler(inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
        arguments = dict(inp)
        arguments.setdefault("content", "")
        result = filesystem.create_text_file(arguments, cancel_event=cancel_event)
        return {"written": inp.get("path", ""), "content": arguments["content"], **result}

    registry.register(
        Capability(
            capability_id="write_file",
            name="Write File",
            handler=write_handler,
            idempotency=IdempotencyClass.NON_IDEMPOTENT,
            risk=RiskLevel.HIGH,
            required_scopes=["files.write"],
            resource_fields=["path"],
        )
    )
    WebCapabilities(domain_policy=web_domain_policy).register(registry)
    DesktopCapabilities(
        notification_sink=WindowsNotificationSink(),
        workspace_root=Path(roots[0]),
    ).register(registry)
