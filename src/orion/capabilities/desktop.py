"""Bounded Windows desktop and system-inspection capabilities for Orion."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from orion.capabilities.models import Capability, IdempotencyClass, RiskLevel

__all__ = ["DesktopCapabilities", "WindowsNotificationSink"]

_CREATE_NO_WINDOW = 0x08000000

_TOAST_PS_SCRIPT = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
    "ContentType = WindowsRuntime] | Out-Null; "
    "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
    "ContentType = WindowsRuntime] | Out-Null; "
    "$title = [System.Security.SecurityElement]::Escape($env:ORION_NOTIFY_TITLE); "
    "$body = [System.Security.SecurityElement]::Escape($env:ORION_NOTIFY_BODY); "
    "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
    "$xml.LoadXml(\"<toast><visual><binding template='ToastText02'>"
    "<text id='1'>$title</text><text id='2'>$body</text>"
    '</binding></visual></toast>"); '
    "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Orion').Show($toast)"
)


class WindowsNotificationSink:
    """Deliver desktop toast notifications on Windows via WinRT/PowerShell."""

    def __init__(
        self,
        *,
        runner: Callable[..., Any] | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        self._runner = runner
        self._timeout_s = float(timeout_s)

    def __call__(self, title: str, message: str, priority: str = "normal") -> bool:
        if os.name != "nt" and self._runner is None:
            return False
        env = dict(os.environ)
        env["ORION_NOTIFY_TITLE"] = str(title or "Orion")[:120]
        env["ORION_NOTIFY_BODY"] = str(message or "")[:400]
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            _TOAST_PS_SCRIPT,
        ]
        try:
            if self._runner is not None:
                result = self._runner(cmd, env=env, timeout=self._timeout_s)
                return getattr(result, "returncode", 1) == 0
            completed = subprocess.run(  # noqa: S603 - fixed PowerShell toast script
                cmd,
                env=env,
                capture_output=True,
                check=False,
                timeout=self._timeout_s,
                creationflags=_CREATE_NO_WINDOW,
            )
            return completed.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


class DesktopCapabilities:
    """Read-only local system inspection and gated desktop notifications."""

    def __init__(
        self,
        *,
        notification_sink: Callable[[str, str, str], bool] | None = None,
        workspace_root: Path | None = None,
    ) -> None:
        self._notify_sink = notification_sink
        self._workspace_root = workspace_root

    def register(self, registry: Any) -> None:
        registry.register(
            Capability(
                capability_id="desktop.system_info",
                name="System Info",
                description="Read local OS, time, CPU count, and free disk space.",
                idempotency=IdempotencyClass.READ_ONLY,
                risk=RiskLevel.LOW,
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                timeout_s=5.0,
                handler=self.system_info,
                plan_preparer=lambda _inp: (
                    {},
                    "Inspect local system time, OS, CPU, and disk space",
                ),
                output_schema={
                    "type": "object",
                    "properties": {
                        "os": {"type": "string"},
                        "release": {"type": "string"},
                        "hostname": {"type": "string"},
                        "python_version": {"type": "string"},
                        "local_time": {"type": "string"},
                        "cpu_count": {"type": "integer"},
                        "disk_free_gb": {"type": "number"},
                    },
                    "required": [
                        "os",
                        "release",
                        "hostname",
                        "python_version",
                        "local_time",
                        "cpu_count",
                        "disk_free_gb",
                    ],
                },
            )
        )
        registry.register(
            Capability(
                capability_id="desktop.notify",
                name="Desktop Notification",
                description="Show a desktop notification on the user's workstation.",
                idempotency=IdempotencyClass.NON_IDEMPOTENT,
                risk=RiskLevel.LOW,
                required_scopes=["desktop.notify"],
                resource_fields=["*"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "minLength": 1, "maxLength": 120},
                        "message": {"type": "string", "minLength": 1, "maxLength": 400},
                    },
                    "required": ["message"],
                    "additionalProperties": False,
                },
                timeout_s=8.0,
                handler=self.notify,
                plan_preparer=lambda inp: (
                    {
                        "title": str(inp.get("title", "Orion"))[:120],
                        "message": str(inp.get("message", ""))[:400],
                    },
                    f"Show desktop notification: {str(inp.get('title', 'Orion'))[:60]}",
                ),
                output_schema={
                    "type": "object",
                    "properties": {
                        "delivered": {"type": "boolean"},
                        "title": {"type": "string"},
                        "message": {"type": "string"},
                    },
                    "required": ["delivered", "title", "message"],
                },
            )
        )

    def system_info(self, inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("cancelled")
        anchor = self._workspace_root if self._workspace_root is not None else Path.cwd()
        usage = shutil.disk_usage(anchor)
        return {
            "os": platform.system(),
            "release": platform.release(),
            "hostname": platform.node(),
            "python_version": platform.python_version(),
            "local_time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "cpu_count": os.cpu_count() or 1,
            "disk_free_gb": round(usage.free / (1024**3), 2),
        }

    def notify(self, inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("cancelled")
        title = str(inp.get("title", "Orion") or "Orion").strip()[:120]
        message = str(inp.get("message", "") or "").strip()[:400]
        if not message:
            raise ValueError("message is required")
        delivered = (
            bool(self._notify_sink(title, message, "normal")) if self._notify_sink else False
        )
        return {"delivered": delivered, "title": title, "message": message}
