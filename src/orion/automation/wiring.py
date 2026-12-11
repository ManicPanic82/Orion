"""Production wiring for Orion automation.

A Core composition root can build a fully configured :class:`AutomationService`
from an :class:`AutomationConfig`. The service is a thin, audited facade over
the hardened :class:`~orion.automation.executor.AutomationExecutor`: it adds no
new execution path, no unrestricted shell, and no way to widen the allowlist
or approved roots after construction.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from orion.config.providers import ProviderConfiguration

from orion.automation.executor import AutomationExecutor
from orion.automation.models import (
    AutomationAudit,
    CommandProfile,
    ExecutionRequest,
    ExecutionResult,
    IdempotencyClass,
)
from orion.automation.workspace import redact_text

# The service layer deliberately refuses to wire an unrestricted shell, even
# though the lower-level executor can be configured with one explicitly.
_SHELL_EXECUTABLES = frozenset(
    {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "sh", "bash", "zsh"}
)


@dataclass(slots=True)
class AutomationConfig:
    """Explicit, default-deny configuration for an automation service."""

    approved_roots: list[str] = field(default_factory=list)
    allowed_executables: set[str] = field(default_factory=set)
    permission_gateway: Any = None
    default_timeout_s: float = 30.0
    output_cap: int = 64 * 1024
    profiles: list[CommandProfile] = field(default_factory=list)

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.approved_roots:
            problems.append("approved_roots required (default deny)")
        if not self.allowed_executables:
            problems.append("allowed_executables required (default deny)")
        shells = sorted(
            name
            for name in self.allowed_executables
            if Path(name).name.lower() in _SHELL_EXECUTABLES
        )
        if shells:
            problems.append("unrestricted shell executables are not allowed: " + ", ".join(shells))
        if self.default_timeout_s <= 0:
            problems.append("default_timeout_s must be positive")
        if self.output_cap <= 0:
            problems.append("output_cap must be positive")
        return problems


class AutomationService:
    """Audited, scoped automation facade over :class:`AutomationExecutor`."""

    def __init__(
        self, config: AutomationConfig, *, executor: AutomationExecutor | None = None
    ) -> None:
        problems = config.validate()
        if problems:
            raise ValueError("invalid automation configuration: " + "; ".join(problems))
        self._config = config
        self._executor = executor or AutomationExecutor(
            approved_roots=list(config.approved_roots),
            allowed_executables=set(config.allowed_executables),
            permission_gateway=config.permission_gateway,
        )
        self._profiles: dict[str, CommandProfile] = {}
        # Bounded: this is an in-memory display/audit trail, not a durable
        # record (the permission gateway's SQLite audit is authoritative).
        self._audit: deque[AutomationAudit] = deque(maxlen=1000)
        self._lock = threading.RLock()
        for profile in config.profiles:
            self.register_profile(profile)

    @property
    def executor(self) -> AutomationExecutor:
        return self._executor

    @property
    def approved_roots(self) -> tuple[str, ...]:
        return self._executor.approved_roots

    @property
    def default_timeout_s(self) -> float:
        return self._config.default_timeout_s

    @property
    def output_cap(self) -> int:
        return self._config.output_cap

    def register_profile(self, profile: CommandProfile) -> CommandProfile:
        if not profile.profile_id or not profile.executable:
            raise ValueError("command profile requires profile_id and executable")
        with self._lock:
            self._profiles[profile.profile_id] = profile
        return profile

    def execute(self, request: ExecutionRequest, *, cancel_event: Any = None) -> ExecutionResult:
        try:
            result = self._executor.execute(request, cancel_event=cancel_event)
        except (PermissionError, ValueError) as exc:
            outcome = "denied" if isinstance(exc, PermissionError) else "error"
            self._append_audit(request, outcome=outcome, error=str(exc))
            raise
        # The audit record must describe what actually happened: a cancelled or
        # timed-out run is not a completed one, even though the executor
        # returned a structured result rather than raising.
        if result.cancelled:
            outcome = "cancelled"
        elif result.timed_out:
            outcome = "timed_out"
        elif result.error or result.exit_code not in (0, None):
            outcome = "failed"
        else:
            outcome = "completed"
        self._append_audit(
            request,
            outcome=outcome,
            exit_code=result.exit_code,
            error=result.error,
            redacted=result.redacted,
        )
        return result

    def run(
        self,
        executable: str,
        args: list[str] | None = None,
        *,
        working_dir: str | None = None,
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
        output_cap: int | None = None,
        task_id: str | None = None,
        correlation_id: str | None = None,
        dry_run: bool = False,
        idempotency: IdempotencyClass = IdempotencyClass.NON_IDEMPOTENT,
    ) -> ExecutionResult:
        request = ExecutionRequest(
            executable=executable,
            args=list(args or []),
            working_dir=working_dir or str(self._executor.approved_roots[0]),
            env=dict(env or {}),
            timeout_s=self._config.default_timeout_s if timeout_s is None else timeout_s,
            output_cap=self._config.output_cap if output_cap is None else output_cap,
            task_id=task_id,
            correlation_id=correlation_id,
            idempotency=idempotency,
            dry_run=dry_run,
        )
        return self.execute(request)

    def run_profile(
        self,
        profile_id: str,
        *,
        extra_args: list[str] | None = None,
        working_dir: str | None = None,
        timeout_s: float | None = None,
        task_id: str | None = None,
        correlation_id: str | None = None,
        dry_run: bool = False,
    ) -> ExecutionResult:
        with self._lock:
            profile = self._profiles.get(profile_id)
        if profile is None:
            raise KeyError(f"command profile not found: {profile_id}")
        return self.run(
            profile.executable,
            [*profile.args, *(extra_args or [])],
            working_dir=working_dir or profile.working_dir or None,
            timeout_s=profile.timeout_s if timeout_s is None else timeout_s,
            task_id=task_id,
            correlation_id=correlation_id,
            dry_run=dry_run,
            idempotency=profile.idempotency,
        )

    def audit_records(self) -> list[AutomationAudit]:
        with self._lock:
            return list(self._audit)

    def _append_audit(
        self,
        request: ExecutionRequest,
        *,
        outcome: str,
        exit_code: int | None = None,
        error: str | None = None,
        redacted: bool = True,
    ) -> None:
        # Request.as_dict() excludes env; error text is redacted. Output is
        # deliberately not copied into the audit record.
        record = AutomationAudit(
            request_id=request.request_id,
            executable=request.executable,
            outcome=outcome,
            exit_code=exit_code,
            error=None if error is None else redact_text(error, []),
            redacted=redacted,
        )
        with self._lock:
            self._audit.append(record)


def create_automation_service(config: AutomationConfig) -> AutomationService:
    """Factory for a Core composition root; validates policy before wiring."""
    return AutomationService(config)


def automation_config_from_providers(
    provider_config: ProviderConfiguration,
    *,
    permission_gateway: Any = None,
) -> AutomationConfig:
    """Translate an opted-in provider document into an automation policy.

    The provider document is validated first, then the result is validated
    again through :meth:`AutomationConfig.validate`. This factory adds no new
    execution path and cannot weaken a check: relative paths, shells,
    executables outside approved roots and missing scopes are rejected before
    an :class:`AutomationService` can be constructed. No automation is enabled
    by default; empty roots/allowlist fail closed through ``validate()``.
    """
    # Deferred to avoid a module-level cycle: the provider document imports the
    # shell policy from this module for its own validation.
    from orion.config.providers import ProviderConfiguration as _ProviderConfiguration

    if not isinstance(provider_config, _ProviderConfiguration):
        raise TypeError("provider_config must be an orion.config.providers.ProviderConfiguration")

    problems = provider_config.validate()
    if problems:
        raise ValueError("invalid provider configuration: " + "; ".join(problems))

    automation = provider_config.automation
    config = AutomationConfig(
        approved_roots=[str(Path(root).resolve(strict=True)) for root in automation.approved_roots],
        allowed_executables={
            str(Path(executable).resolve(strict=True))
            for executable in automation.allowed_executables
        },
        permission_gateway=permission_gateway,
    )
    problems = config.validate()
    if problems:
        raise ValueError("invalid automation configuration: " + "; ".join(problems))
    return config
