"""Process execution service for Orion automation.

Execution is default-deny and layered:

* An **executable allowlist** (``allowed_executables``) is the primary control.
  Only configured, resolved executables may run; a denylist of shells and batch
  launchers is applied on top as defence in depth, never as the sole control.
* **Structured argument arrays** are passed directly to ``subprocess`` with
  ``shell=False``; a shell string is never constructed.
* **Approved roots** bound the working directory.
* A **controlled environment** is built from a fixed inherited allowlist plus a
  deterministic ``PATH``; protected keys (``PATH``/``PYTHONPATH``/``LD_*`` ...)
  cannot be overridden by the request.
* The **Permission Gateway** authorises every execution. The canonical request
  identity (resolved executable, file identity, exact arguments, working
  directory, effective environment, timeout, output cap) is bound into the
  gateway's ``args`` hash, so changing any approved field invalidates approval.
* On Windows, every child is launched **suspended**, assigned to a
  kill-on-close **Job Object**, and only then resumed. If containment cannot be
  established, execution fails closed.

Known limitation: an approved general-purpose interpreter (for example Python)
can itself spawn arbitrary programs, including shells. The allowlist and Job
Object bound *which* program Orion launches and *its lifecycle*, not what an
approved interpreter does with its own process privileges. Stronger isolation
requires an OS sandbox / low-privilege account and is not provided here.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orion.automation.models import ExecutionRequest, ExecutionResult, IdempotencyClass
from orion.automation.windows_job import (
    PROCESS_SET_QUOTA,
    PROCESS_SUSPEND_RESUME,
    PROCESS_TERMINATE,
    WindowsJob,
    WindowsJobError,
    close_handle,
    open_process_handle,
)
from orion.automation.workspace import PathEscapeError, redact_text
from orion.permissions.models import PermissionDecision

log = logging.getLogger(__name__)

# Windows CreateProcess flags used for suspended, job-assigned launch.
_CREATE_SUSPENDED = 0x00000004
_CREATE_NEW_PROCESS_GROUP = 0x00000200

# Defence-in-depth denylist of command interpreters. The executable allowlist
# remains the primary control; this only ensures a misconfigured allowlist that
# names a shell still cannot launch one.
_SHELL_DENYLIST = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "sh",
        "bash",
        "zsh",
        "wscript.exe",
        "cscript.exe",
    }
)

# Batch/script launchers that must never be executed directly.
_SCRIPT_SUFFIX_DENYLIST = frozenset({".bat", ".cmd", ".ps1", ".vbs", ".js", ".wsf"})

# Shell-style first arguments rejected regardless of executable (defence in
# depth; harmless for Python/pytest/ruff which use "-c", "-q", etc.).
_SHELL_ARG_DENYLIST = frozenset(
    {"/c", "/k", "-command", "-encodedcommand", "/command", "/encodedcommand"}
)

# Environment keys that may never be supplied by a request and are stripped
# from the inherited environment (code-loading / resolution hijack vectors).
_PROTECTED_ENV_KEYS = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONINSPECT",
        "PYTHONUSERBASE",
        "PYTHONEXECUTABLE",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "GIT_PAGER",
        "PAGER",
        "GIT_OPTIONAL_LOCKS",
        "GIT_CONFIG_NOSYSTEM",
    }
)

# Keys inherited into the controlled child environment. Everything else is
# dropped, so a request or parent process cannot inject resolution/code-loading
# variables into the child.
_INHERITED_ENV_KEYS = frozenset(
    {
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "TEMP",
        "TMP",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "OS",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "COMMONPROGRAMFILES",
        "USERNAME",
        "USERDOMAIN",
        "COMPUTERNAME",
    }
)

# Deterministic read-only commands: (allowed executable names, argument prefix).
# This allowlist is the *only* way a request is classified as read-only. It is
# owned by this module, never by the model supplying the request. Read-only is
# advisory metadata only; process execution is always authorised as a
# non-idempotent side effect.
_DETERMINISTIC_READ_ONLY_COMMANDS: tuple[tuple[frozenset[str], tuple[str, ...]], ...] = (
    (frozenset({"git.exe", "git"}), ("status",)),
)

_MIN_TIMEOUT_S = 0.1
_MAX_TIMEOUT_S = 600.0
_MAX_OUTPUT_CAP = 1024 * 1024
_TERMINATION_GRACE_S = 5.0


def classify_request(request: ExecutionRequest) -> IdempotencyClass:
    """Deterministically classify the side effects of an execution request.

    Read-only requires both an explicit ``READ_ONLY`` marking *and* a match on
    the fixed allowlist above. Everything else is non-idempotent. This value is
    advisory only and never weakens gateway authorisation for process runs.
    """
    if request.idempotency is not IdempotencyClass.READ_ONLY:
        return IdempotencyClass.NON_IDEMPOTENT
    name = Path(request.executable).name.lower()
    for allowed_names, prefix in _DETERMINISTIC_READ_ONLY_COMMANDS:
        if name in allowed_names and request.args[: len(prefix)] == list(prefix):
            return IdempotencyClass.READ_ONLY
    return IdempotencyClass.NON_IDEMPOTENT


@dataclass(slots=True)
class _PreparedRequest:
    """A fully validated execution request plus its approval-binding identity."""

    working_dir: Path
    executable: str
    args: list[str]
    env: dict[str, str]
    timeout_s: float
    output_cap: int
    file_identity: tuple[int, int, int, int]
    context: dict[str, Any]


def _file_identity(path: Path) -> tuple[int, int, int, int]:
    """Return a stable identity for ``path`` used to detect substitution."""
    stat = path.stat()
    return (int(stat.st_dev), int(stat.st_ino), int(stat.st_size), int(stat.st_mtime_ns))


class AutomationExecutor:
    def __init__(
        self,
        *,
        approved_roots: list[str] | None = None,
        permission_gateway: Any = None,
        allowed_executables: set[str] | None = None,
        max_concurrency: int = 4,
    ) -> None:
        # Mandatory restrictions are immutable after construction. Resolve
        # roots once so a later symlink replacement cannot widen the workspace.
        self._approved_roots = tuple(
            Path(root).resolve(strict=False) for root in (approved_roots or [])
        )
        self._permission_gateway = permission_gateway
        configured_executables = frozenset(str(item) for item in (allowed_executables or set()))
        self._allowed_executables = configured_executables
        self._resolved_executables: dict[str, str] = {}
        for configured in configured_executables:
            resolved = self._resolve_executable(configured)
            if resolved is not None:
                self._resolved_executables[os.path.normcase(configured)] = resolved
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        self._max_concurrency = int(max_concurrency)
        self._concurrency = threading.BoundedSemaphore(self._max_concurrency)

    def _resolve_executable(self, configured: str) -> str | None:
        candidate = Path(configured)
        try:
            if candidate.is_absolute():
                resolved = candidate.resolve(strict=True)
            else:
                located = shutil.which(configured)
                if located is None:
                    return None
                resolved = Path(located).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not resolved.is_file():
            return None
        # A relative (PATH-discovered) name must not resolve inside an approved
        # workspace root, where a dropped file could be discovered as a tool.
        if not candidate.is_absolute() and any(
            resolved.is_relative_to(root) for root in self._approved_roots
        ):
            return None
        return str(resolved)

    @property
    def approved_roots(self) -> tuple[str, ...]:
        return tuple(str(root) for root in self._approved_roots)

    @property
    def allowed_executables(self) -> frozenset[str]:
        return self._allowed_executables

    @property
    def permission_gateway(self) -> Any:
        return self._permission_gateway

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    # -- validation ------------------------------------------------------

    def _validate_shell_prohibition(self, request: ExecutionRequest, resolved: str) -> None:
        """Reject shell interpreters, script launchers and shell-style args."""
        resolved_name = Path(resolved).name.lower()
        requested_name = Path(request.executable).name.lower()
        if resolved_name in _SHELL_DENYLIST or requested_name in _SHELL_DENYLIST:
            raise ValueError(f"shell execution is prohibited: {request.executable}")
        if Path(resolved).suffix.lower() in _SCRIPT_SUFFIX_DENYLIST:
            raise ValueError(f"script launcher execution is prohibited: {resolved}")
        for arg in request.args:
            if not isinstance(arg, str):
                raise ValueError("arguments must be strings")
            if "\x00" in arg:
                raise ValueError("arguments must not contain NUL")
        if request.args:
            first = request.args[0]
            if first.startswith("!"):
                raise ValueError(f"shell execution prohibited via shebang: {first}")
            if first.strip().lower() in _SHELL_ARG_DENYLIST:
                raise ValueError(f"shell execution prohibited via flag: {first}")

    def validate_request(self, request: ExecutionRequest) -> tuple[Path, str]:
        """Validate allowlist, roots, environment and shell policy.

        Returns the resolved working directory and resolved executable. Raises
        ``ValueError``/``PathEscapeError`` and never executes anything.
        """
        if not self._allowed_executables:
            raise ValueError("AutomationExecutor requires an allowed_executables allowlist")
        executable_key = os.path.normcase(request.executable)
        resolved_executable = self._resolved_executables.get(executable_key)
        if resolved_executable is None:
            raise ValueError(
                f"executable is not allowlisted or could not be resolved: {request.executable}"
            )
        try:
            current_executable = Path(resolved_executable).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("allowlisted executable is no longer available") from exc
        if os.path.normcase(str(current_executable)) != os.path.normcase(resolved_executable):
            raise ValueError("allowlisted executable target changed after configuration")
        if not current_executable.is_file():
            raise ValueError("allowlisted executable is no longer a file")

        self._validate_shell_prohibition(request, str(current_executable))

        protected_overrides = {
            key.upper()
            for key in (request.env or {})
            if key.upper() in _PROTECTED_ENV_KEYS or key.upper().startswith("GIT_")
        }
        if protected_overrides:
            raise ValueError(
                "environment cannot override executable resolution or code-loading keys: "
                + ", ".join(sorted(protected_overrides))
            )

        if not self._approved_roots:
            raise ValueError("AutomationExecutor requires approved_roots")
        requested_root = request.working_dir or str(self._approved_roots[0])
        resolved = Path(requested_root).resolve(strict=False)
        if not any(resolved.is_relative_to(root) for root in self._approved_roots):
            raise PathEscapeError(f"path {resolved} is outside approved roots")
        return resolved, str(current_executable)

    def _build_environment(self, executable: str, request_env: dict[str, str]) -> dict[str, str]:
        """Build a controlled, deterministic child environment."""
        inherited: dict[str, str] = {}
        allowed = {key.upper() for key in _INHERITED_ENV_KEYS}
        for key, value in os.environ.items():
            if key.upper() in allowed:
                inherited[key] = value
        # ``os.environ`` is case-insensitive on Windows, so this resolves the
        # real system root regardless of how it is cased in the parent block.
        system_root = os.environ.get("SYSTEMROOT") or inherited.get("SYSTEMROOT") or r"C:\Windows"
        executable_dir = str(Path(executable).parent)
        safe_paths = [
            executable_dir,
            os.path.join(system_root, "System32"),
            system_root,
        ]
        inherited["PATH"] = os.pathsep.join(dict.fromkeys(p for p in safe_paths if p))
        for key, value in (request_env or {}).items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("environment entries must be string pairs")
            if key.upper() in _PROTECTED_ENV_KEYS or key.upper().startswith("GIT_"):
                raise ValueError(
                    "environment cannot override executable resolution or code-loading keys: " + key
                )
            inherited[key] = value
        return inherited

    @staticmethod
    def _clamp_timeout(value: Any) -> float:
        try:
            timeout = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout_s must be numeric") from exc
        if timeout != timeout or timeout in (float("inf"), float("-inf")):
            raise ValueError("timeout_s must be finite")
        return max(_MIN_TIMEOUT_S, min(timeout, _MAX_TIMEOUT_S))

    @staticmethod
    def _clamp_output_cap(value: Any) -> int:
        try:
            cap = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("output_cap must be an integer") from exc
        if cap < 0:
            raise ValueError("output_cap must be >= 0")
        return min(cap, _MAX_OUTPUT_CAP)

    def _prepare(self, request: ExecutionRequest) -> _PreparedRequest:
        working_dir, executable = self.validate_request(request)
        args = list(request.args)
        env = self._build_environment(executable, request.env or {})
        timeout_s = self._clamp_timeout(request.timeout_s)
        output_cap = self._clamp_output_cap(request.output_cap)
        identity = _file_identity(Path(executable))
        effective = classify_request(request)
        context: dict[str, Any] = {
            "executable": request.executable,
            "resolved_executable": executable,
            "executable_identity": list(identity),
            "args": args,
            "working_dir": str(working_dir),
            "env": dict(sorted(env.items())),
            "timeout_s": timeout_s,
            "output_cap": output_cap,
            "idempotency": effective.value,
            "shell": "disabled",
        }
        return _PreparedRequest(
            working_dir=working_dir,
            executable=executable,
            args=args,
            env=env,
            timeout_s=timeout_s,
            output_cap=output_cap,
            file_identity=identity,
            context=context,
        )

    def build_approval_context(self, request: ExecutionRequest) -> dict[str, Any]:
        """Return the canonical approval-binding context for ``request``.

        Any approval for ``automation.execute`` must be requested with exactly
        these ``args`` (and matching ``task_id``/``step_id``) so that the
        gateway's argument hash binds the whole validated request.
        """
        return dict(self._prepare(request).context)

    # -- authorisation ---------------------------------------------------

    def _permission_check(self, request: ExecutionRequest, prepared: _PreparedRequest) -> None:
        if self._permission_gateway is None:
            # Fail closed: process execution always requires the gateway.
            raise PermissionError("permission gateway unavailable")
        # Process execution is always a non-idempotent side effect. Never label
        # it read-only, which would let the gateway allow it unscoped.
        decision = self._permission_gateway.decide(
            "automation.execute",
            "*",
            idempotency="non_idempotent",
            task_id=request.task_id,
            step_id=request.request_id,
            args=prepared.context,
        )
        if decision.decision is not PermissionDecision.ALLOW:
            raise PermissionError(
                f"permission {decision.decision.value}: {decision.rationale_code}"
            )

    # -- launch / containment -------------------------------------------

    def _revalidate_before_launch(self, prepared: _PreparedRequest) -> None:
        """Re-verify executable identity immediately before launch."""
        try:
            current = Path(prepared.executable).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("executable disappeared before launch") from exc
        if os.path.normcase(str(current)) != os.path.normcase(prepared.executable):
            raise ValueError("executable identity changed before launch")
        try:
            identity = _file_identity(current)
        except OSError as exc:
            raise ValueError("executable identity could not be verified before launch") from exc
        if identity != prepared.file_identity:
            raise ValueError("executable contents changed before launch")

    def _launch(self, prepared: _PreparedRequest) -> tuple[subprocess.Popen, WindowsJob | None]:
        """Launch the process, contained in a kill-on-close job on Windows.

        Raises ``ValueError`` if containment cannot be established so the caller
        fails closed rather than running unconfined.
        """
        creationflags = 0
        job: WindowsJob | None = None
        if os.name == "nt":
            try:
                job = WindowsJob()
            except WindowsJobError as exc:
                raise ValueError(f"process containment unavailable: {exc}") from exc
            creationflags = _CREATE_SUSPENDED | _CREATE_NEW_PROCESS_GROUP
        try:
            proc = subprocess.Popen(
                [prepared.executable, *prepared.args],
                cwd=str(prepared.working_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=prepared.env,
                text=False,
                creationflags=creationflags,
            )
        except Exception:
            if job is not None:
                job.close()
            raise
        if job is not None:
            try:
                handle = open_process_handle(
                    proc.pid, PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_SUSPEND_RESUME
                )
                try:
                    job.assign_and_resume(handle, proc.pid)
                finally:
                    close_handle(handle)
            except Exception as exc:
                with contextlib.suppress(Exception):
                    proc.kill()
                with contextlib.suppress(Exception):
                    proc.wait(timeout=_TERMINATION_GRACE_S)
                job.close()
                raise ValueError(f"process containment unavailable: {exc}") from exc
        return proc, job

    def _terminate_and_confirm(self, proc: subprocess.Popen, job: WindowsJob | None) -> bool:
        """Terminate the process tree and confirm exit. Returns True if confirmed."""
        if job is not None:
            with contextlib.suppress(Exception):
                job.terminate()
        else:
            with contextlib.suppress(Exception):
                proc.terminate()
        try:
            proc.wait(timeout=_TERMINATION_GRACE_S)
            return True
        except subprocess.TimeoutExpired:
            pass
        with contextlib.suppress(Exception):
            proc.kill()
        try:
            proc.wait(timeout=_TERMINATION_GRACE_S)
            return True
        except subprocess.TimeoutExpired:
            return False

    def _reader(self, pipe, chunks: list[str], cap: int, state: dict[str, Any]) -> None:
        """Drain ``pipe`` keeping at most ``cap`` characters (discard the rest)."""
        total = 0
        try:
            while True:
                data = pipe.read(4096)
                if not data:
                    break
                text = data.decode("utf-8", errors="replace")
                if total < cap:
                    keep = text[: cap - total]
                    chunks.append(keep)
                    total += len(keep)
                elif text:
                    state["truncated"] = True
        finally:
            with contextlib.suppress(Exception):
                pipe.close()

    def execute(self, request: ExecutionRequest, *, cancel_event: Any = None) -> ExecutionResult:
        prepared = self._prepare(request)
        if request.dry_run:
            return ExecutionResult(
                request_id=request.request_id, exit_code=0, stdout="dry run", stderr=""
            )
        self._permission_check(request, prepared)

        acquired = self._concurrency.acquire(timeout=prepared.timeout_s)
        if not acquired:
            return ExecutionResult(
                request_id=request.request_id,
                error="execution concurrency limit reached",
                termination_confirmed=True,
            )
        try:
            return self._execute_prepared(request, prepared, cancel_event)
        finally:
            self._concurrency.release()

    def _execute_prepared(
        self,
        request: ExecutionRequest,
        prepared: _PreparedRequest,
        cancel_event: Any,
    ) -> ExecutionResult:
        result = ExecutionResult(request_id=request.request_id)
        start = time.monotonic()
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []
        out_state: dict[str, Any] = {"truncated": False}
        err_state: dict[str, Any] = {"truncated": False}

        # Final identity re-check closes the approval->launch window as far as
        # is practical before the process is created.
        try:
            self._revalidate_before_launch(prepared)
            proc, job = self._launch(prepared)
        except Exception as exc:
            result.error = str(exc)
            result.duration_s = time.monotonic() - start
            result.termination_confirmed = True
            return result

        t_out = threading.Thread(
            target=self._reader,
            args=(proc.stdout, stdout_chunks, prepared.output_cap, out_state),
            daemon=True,
        )
        t_err = threading.Thread(
            target=self._reader,
            args=(proc.stderr, stderr_chunks, prepared.output_cap, err_state),
            daemon=True,
        )
        t_out.start()
        t_err.start()

        timed_out = False
        cancelled = False
        confirmed = False
        try:
            try:
                while proc.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    if time.monotonic() - start >= prepared.timeout_s:
                        timed_out = True
                        break
                    time.sleep(0.05)
            except Exception as exc:
                result.error = str(exc)

            # Confirm termination for cancelled/timed-out runs; for natural
            # exits just reap. Job close then reaps surviving descendants.
            if cancelled or timed_out:
                confirmed = self._terminate_and_confirm(proc, job)
            else:
                try:
                    proc.wait(timeout=_TERMINATION_GRACE_S)
                    confirmed = True
                except subprocess.TimeoutExpired:
                    confirmed = self._terminate_and_confirm(proc, job)
                except Exception as exc:
                    result.error = result.error or str(exc)
                    confirmed = self._terminate_and_confirm(proc, job)
        finally:
            if job is not None:
                # Kill-on-close reaps descendants that outlived the main process.
                with contextlib.suppress(Exception):
                    job.close()
            t_out.join(timeout=_TERMINATION_GRACE_S)
            t_err.join(timeout=_TERMINATION_GRACE_S)

        stdout = "".join(stdout_chunks)
        stderr = "".join(stderr_chunks)
        result.stdout = redact_text(stdout, [])
        result.stderr = redact_text(stderr, [])
        result.exit_code = proc.returncode
        result.timed_out = timed_out
        result.cancelled = cancelled
        result.termination_confirmed = confirmed
        result.output_truncated = bool(out_state["truncated"] or err_state["truncated"])
        result.duration_s = time.monotonic() - start
        result.redacted = True
        if not confirmed and result.error is None:
            result.error = "process termination could not be confirmed"
        return result

    # PowerShell helper
    def run_powershell(
        self, script: str, *, request: ExecutionRequest | None = None
    ) -> ExecutionResult:
        """Always refused: Orion never launches a PowerShell command interpreter."""
        raise ValueError("shell execution is prohibited: powershell")
