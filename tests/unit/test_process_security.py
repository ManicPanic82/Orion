"""Milestone 7 restricted process-execution security regression tests.

These tests assert the hardened behaviour of
:class:`orion.automation.executor.AutomationExecutor`:

* only allowlisted, resolved executables run;
* shells, batch/script launchers and shell-style arguments are refused even
  when the allowlist is misconfigured to name one;
* arguments are passed as structured arrays (never a shell string);
* the child environment is controlled and cannot override resolution or
  code-loading keys;
* the working directory is confined to approved roots;
* approval binds the complete resolved request, so any change to executable,
  identity, arguments, working directory, environment, timeout or output cap
  invalidates it;
* approvals expire and are single-use;
* cancellation and timeout terminate the child and confirm termination;
* Windows Job Object containment reaps descendants;
* uncertain termination is reported honestly rather than claimed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from orion.automation import AutomationExecutor, ExecutionRequest, IdempotencyClass
from orion.automation.windows_job import pid_is_alive
from orion.permissions import (
    AutonomyMode,
    PermissionDecision,
    PermissionGateway,
    PermissionGrant,
)


def _allow_gateway() -> PermissionGateway:
    """Gateway that authorises every ``automation.execute`` request."""
    gateway = PermissionGateway(mode=AutonomyMode.INDEPENDENT)
    gateway.add_grant(
        PermissionGrant(
            capability_id="automation.execute",
            action="automation.execute",
            resource="*",
        )
    )
    return gateway


def _executor(root: Path, *, allowed: set[str] | None = None, gateway=None) -> AutomationExecutor:
    return AutomationExecutor(
        approved_roots=[str(root)],
        allowed_executables=allowed if allowed is not None else {sys.executable},
        permission_gateway=gateway if gateway is not None else _allow_gateway(),
    )


def _python(request_id: str = "", **kwargs) -> ExecutionRequest:
    data = {
        "executable": sys.executable,
        "args": ["-c", "print('ok')"],
        "idempotency": IdempotencyClass.NON_IDEMPOTENT,
    }
    data.update(kwargs)
    if request_id:
        data["request_id"] = request_id
    return ExecutionRequest(**data)


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# -- allowlist -------------------------------------------------------------


def test_allowlisted_executable_executes(tmp_path: Path) -> None:
    result = _executor(tmp_path).execute(_python(working_dir=str(tmp_path), timeout_s=10))
    assert result.exit_code == 0
    assert "ok" in result.stdout


@pytest.mark.parametrize("name", ["cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "evil.exe"])
def test_non_allowlisted_executables_are_rejected(tmp_path: Path, name: str) -> None:
    executor = _executor(tmp_path)
    with pytest.raises(ValueError, match="not allowlisted"):
        executor.validate_request(ExecutionRequest(executable=name, args=["--help"]))


def test_executor_without_allowlist_fails_closed(tmp_path: Path) -> None:
    executor = AutomationExecutor(
        approved_roots=[str(tmp_path)],
        allowed_executables=set(),
        permission_gateway=_allow_gateway(),
    )
    with pytest.raises(ValueError, match="requires an allowed_executables allowlist"):
        executor.validate_request(_python(working_dir=str(tmp_path)))


# -- shell prohibition (defence in depth) ----------------------------------


def test_shell_interpreters_rejected_even_when_allowlisted(tmp_path: Path) -> None:
    fake_powershell = _write(tmp_path / "powershell.exe", "not a real interpreter")
    executor = _executor(tmp_path, allowed={sys.executable, str(fake_powershell)})
    with pytest.raises(ValueError, match="shell execution is prohibited"):
        executor.validate_request(
            ExecutionRequest(executable=str(fake_powershell), args=["-Command", "Get-Date"])
        )


def test_batch_and_script_launchers_rejected(tmp_path: Path) -> None:
    for suffix in (".bat", ".cmd", ".ps1", ".vbs"):
        script = _write(tmp_path / f"tool{suffix}", "echo hi")
        executor = _executor(tmp_path, allowed={sys.executable, str(script)})
        with pytest.raises(ValueError, match="script launcher execution is prohibited"):
            executor.validate_request(
                ExecutionRequest(executable=str(script), working_dir=str(tmp_path))
            )


@pytest.mark.parametrize("flag", ["/c", "/k", "-command", "-encodedcommand", "/command"])
def test_shell_style_arguments_rejected(tmp_path: Path, flag: str) -> None:
    executor = _executor(tmp_path)
    with pytest.raises(ValueError, match="shell execution prohibited via flag"):
        executor.validate_request(
            ExecutionRequest(
                executable=sys.executable,
                args=[flag, "echo hi"],
                working_dir=str(tmp_path),
            )
        )


def test_shebang_argument_rejected(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    with pytest.raises(ValueError, match="shell execution prohibited via shebang"):
        executor.validate_request(
            ExecutionRequest(executable=sys.executable, args=["!cmd"], working_dir=str(tmp_path))
        )


def test_nul_in_arguments_rejected(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    with pytest.raises(ValueError, match="must not contain NUL"):
        executor.validate_request(
            ExecutionRequest(
                executable=sys.executable,
                args=["-c", "print('a')\x00rm"],
                working_dir=str(tmp_path),
            )
        )


# -- structured arguments --------------------------------------------------


def test_arguments_are_not_shell_interpolated(tmp_path: Path) -> None:
    # Shell metacharacters must reach the child literally, never be expanded.
    script = "print('a&b|c>d<e')"
    result = _executor(tmp_path).execute(
        ExecutionRequest(
            executable=sys.executable,
            args=["-c", script],
            working_dir=str(tmp_path),
            timeout_s=10,
            idempotency=IdempotencyClass.NON_IDEMPOTENT,
        )
    )
    assert result.exit_code == 0
    assert result.stdout.strip() == "a&b|c>d<e"


# -- environment -----------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "PATH",
        "PATHEXT",
        "PYTHONPATH",
        "PYTHONHOME",
        "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES",
        "GIT_DIR",
    ],
)
def test_environment_cannot_override_protected_keys(tmp_path: Path, key: str) -> None:
    executor = _executor(tmp_path)
    with pytest.raises(ValueError, match="environment cannot override"):
        executor.validate_request(
            ExecutionRequest(
                executable=sys.executable,
                working_dir=str(tmp_path),
                env={key: "C:/attacker"},
            )
        )


def test_child_environment_is_controlled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORION_LEAK_TEST", "leaked-secret")
    monkeypatch.setenv("PATH", "C:\\attacker-dir;" + os.environ.get("PATH", ""))

    script = (
        "import os;"
        "print('LEAK=' + str(os.environ.get('ORION_LEAK_TEST')));"
        "print('PATH=' + os.environ.get('PATH',''));"
        "print('ALLOWED=' + os.environ.get('ORION_ALLOWED',''))"
    )
    result = _executor(tmp_path).execute(
        ExecutionRequest(
            executable=sys.executable,
            args=["-c", script],
            working_dir=str(tmp_path),
            env={"ORION_ALLOWED": "forwarded"},
            timeout_s=10,
        )
    )
    assert result.exit_code == 0
    assert "leaked-secret" not in result.stdout
    assert "attacker-dir" not in result.stdout
    assert "ALLOWED=forwarded" in result.stdout


# -- working directory -----------------------------------------------------


def test_working_directory_outside_roots_rejected(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    with pytest.raises(ValueError, match="outside approved roots"):
        executor.validate_request(
            ExecutionRequest(
                executable=sys.executable,
                working_dir=str(tmp_path / ".." / "outside"),
            )
        )


# -- approval binding ------------------------------------------------------


def _supervised_gateway() -> PermissionGateway:
    return PermissionGateway(mode=AutonomyMode.SUPERVISED)


def test_approval_binds_every_resolved_field(tmp_path: Path) -> None:
    gateway = _supervised_gateway()
    executor = _executor(tmp_path, gateway=gateway)
    request = _python(task_id="task-1", working_dir=str(tmp_path), timeout_s=10)
    context = executor.build_approval_context(request)

    tamperings: dict[str, object] = {
        "args": ["-c", "print('tampered')"],
        "working_dir": str(tmp_path / "elsewhere"),
        "env": {"ORION_TAMPER": "1"},
        "timeout_s": context["timeout_s"] + 5,
        "output_cap": context["output_cap"] + 1,
        "resolved_executable": str(tmp_path / "evil.exe"),
        "executable_identity": [0, 0, 0, 0],
        "shell": "enabled",
    }
    for field, value in tamperings.items():
        approval = gateway.request_approval(
            capability_id="automation.execute",
            resource="*",
            task_id=request.task_id,
            step_id=request.request_id,
            args=context,
        )
        gateway.approve(approval.approval_id)
        tampered = dict(context)
        tampered[field] = value
        decision = gateway.decide(
            "automation.execute",
            "*",
            task_id=request.task_id,
            step_id=request.request_id,
            args=tampered,
            approval_id=approval.approval_id,
            idempotency="non_idempotent",
        )
        assert decision.decision is PermissionDecision.DENY, f"{field} was not bound"

    # The untampered context is still accepted.
    approval = gateway.request_approval(
        capability_id="automation.execute",
        resource="*",
        task_id=request.task_id,
        step_id=request.request_id,
        args=context,
    )
    gateway.approve(approval.approval_id)
    allowed = gateway.decide(
        "automation.execute",
        "*",
        task_id=request.task_id,
        step_id=request.request_id,
        args=context,
        approval_id=approval.approval_id,
        idempotency="non_idempotent",
    )
    assert allowed.decision is PermissionDecision.ALLOW


def test_one_time_approval_cannot_be_replayed(tmp_path: Path) -> None:
    gateway = _supervised_gateway()
    executor = _executor(tmp_path, gateway=gateway)
    request = _python(task_id="task-1", working_dir=str(tmp_path), timeout_s=10)
    context = executor.build_approval_context(request)
    approval = gateway.request_approval(
        capability_id="automation.execute",
        resource="*",
        task_id=request.task_id,
        step_id=request.request_id,
        args=context,
    )
    gateway.approve(approval.approval_id)
    kwargs = {
        "task_id": request.task_id,
        "step_id": request.request_id,
        "args": context,
        "approval_id": approval.approval_id,
        "idempotency": "non_idempotent",
    }
    assert gateway.decide("automation.execute", "*", **kwargs).decision is PermissionDecision.ALLOW
    assert gateway.decide("automation.execute", "*", **kwargs).decision is PermissionDecision.DENY


def test_stale_approval_is_rejected(tmp_path: Path) -> None:
    gateway = _supervised_gateway()
    executor = _executor(tmp_path, gateway=gateway)
    request = _python(task_id="task-1", working_dir=str(tmp_path), timeout_s=10)
    context = executor.build_approval_context(request)
    approval = gateway.request_approval(
        capability_id="automation.execute",
        resource="*",
        task_id=request.task_id,
        step_id=request.request_id,
        args=context,
        ttl_seconds=1,
    )
    gateway.approve(approval.approval_id)
    time.sleep(1.2)
    decision = gateway.decide(
        "automation.execute",
        "*",
        task_id=request.task_id,
        step_id=request.request_id,
        args=context,
        approval_id=approval.approval_id,
        idempotency="non_idempotent",
    )
    assert decision.decision is PermissionDecision.DENY


def test_execution_without_grant_or_approval_is_denied(tmp_path: Path) -> None:
    marker = tmp_path / "must-not-exist.txt"
    gateway = _supervised_gateway()
    executor = _executor(tmp_path, gateway=gateway)
    request = _python(
        working_dir=str(tmp_path),
        args=["-c", f"open(r'{marker}', 'w').write('ran')"],
    )
    with pytest.raises(PermissionError):
        executor.execute(request)
    assert not marker.exists()


# -- executable substitution ----------------------------------------------


def test_executable_substitution_between_approval_and_launch_fails_closed(
    tmp_path: Path,
) -> None:
    tool = tmp_path / "tool.exe"
    shutil.copy2(sys.executable, tool)
    executor = _executor(tmp_path, allowed={str(tool)})
    request = ExecutionRequest(
        executable=str(tool),
        args=["-c", "print('should-not-run')"],
        working_dir=str(tmp_path),
        timeout_s=10,
    )
    prepared = executor._prepare(request)
    # Replace the approved executable's contents after approval/prepare.
    with tool.open("ab") as handle:
        handle.write(b"\x00" * 32)

    result = executor._execute_prepared(request, prepared, None)
    assert result.exit_code is None
    assert result.error is not None
    assert "changed before launch" in result.error


# -- termination -----------------------------------------------------------


def test_timeout_terminates_and_confirms(tmp_path: Path) -> None:
    result = _executor(tmp_path).execute(
        ExecutionRequest(
            executable=sys.executable,
            args=["-c", "import time; time.sleep(30)"],
            working_dir=str(tmp_path),
            timeout_s=0.4,
        )
    )
    assert result.timed_out is True
    assert result.cancelled is False
    assert result.termination_confirmed is True
    assert result.exit_code is not None


def test_cancellation_terminates_and_confirms(tmp_path: Path) -> None:
    beat = tmp_path / "beat.txt"
    script = _write(
        tmp_path / "beat.py",
        "import time\n"
        "from pathlib import Path\n"
        f"beat = Path(r'{beat}')\n"
        "while True:\n"
        "    with beat.open('a') as f:\n"
        "        f.write('x')\n"
        "    time.sleep(0.05)\n",
    )
    cancel = threading.Event()
    results = []
    worker = threading.Thread(
        target=lambda: results.append(
            _executor(tmp_path).execute(
                ExecutionRequest(
                    executable=sys.executable,
                    args=[str(script)],
                    working_dir=str(tmp_path),
                    timeout_s=30,
                ),
                cancel_event=cancel,
            )
        ),
        daemon=True,
    )
    worker.start()
    try:
        # Wait for observable child activity instead of assuming process startup
        # completes within an arbitrary timer delay on every Windows machine.
        startup_deadline = time.monotonic() + 10
        while not beat.exists() and worker.is_alive() and time.monotonic() < startup_deadline:
            time.sleep(0.01)
        assert beat.exists(), "child did not start before the startup deadline"
        cancel.set()
        worker.join(timeout=5)
        assert not worker.is_alive(), "execution did not finish after cancellation"
    finally:
        cancel.set()
        worker.join(timeout=5)

    assert len(results) == 1
    result = results[0]
    assert result.cancelled is True
    assert result.termination_confirmed is True
    size_after = beat.stat().st_size
    time.sleep(0.4)
    assert beat.stat().st_size == size_after, "child kept running after cancellation"


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object containment")
def test_job_object_reaps_grandchildren(tmp_path: Path) -> None:
    beat = tmp_path / "grand-beat.txt"
    grand = _write(
        tmp_path / "grand.py",
        "import time\n"
        "from pathlib import Path\n"
        f"beat = Path(r'{beat}')\n"
        "while True:\n"
        "    with beat.open('a') as f:\n"
        "        f.write('x')\n"
        "    time.sleep(0.05)\n",
    )
    pid_file = tmp_path / "grand.pid"
    child = _write(
        tmp_path / "child.py",
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, r'{grand}'])\n"
        f"open(r'{pid_file}', 'w').write(str(p.pid))\n"
        "time.sleep(30)\n",
    )
    # Terminate only after the grandchild is observably running. A fixed short
    # timeout raced cold Python startup on loaded CI machines. Timeout
    # termination itself is covered by test_timeout_terminates_and_confirms.
    cancel = threading.Event()
    results = []
    worker = threading.Thread(
        target=lambda: results.append(
            _executor(tmp_path).execute(
                ExecutionRequest(
                    executable=sys.executable,
                    args=[str(child)],
                    working_dir=str(tmp_path),
                    timeout_s=30,
                ),
                cancel_event=cancel,
            )
        ),
        daemon=True,
    )
    worker.start()
    try:
        deadline = time.monotonic() + 15
        while not pid_file.exists() and worker.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert pid_file.exists(), "grandchild was never started"
        deadline = time.monotonic() + 5
        while not beat.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert beat.exists(), "grandchild produced no observable activity"
        cancel.set()
        worker.join(timeout=10)
        assert not worker.is_alive(), "execution did not finish after cancellation"
    finally:
        cancel.set()
        worker.join(timeout=10)

    assert len(results) == 1
    result = results[0]
    assert result.cancelled is True
    assert result.termination_confirmed is True

    size_after = beat.stat().st_size
    time.sleep(0.5)
    assert beat.stat().st_size == size_after, "grandchild survived job containment"
    grand_pid = int(pid_file.read_text())
    assert not pid_is_alive(grand_pid), "grandchild process is still alive"


def test_uncertain_termination_is_reported(tmp_path: Path) -> None:
    class StuckProcess:
        returncode = None

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            raise subprocess.TimeoutExpired("stuck", timeout)

    executor = _executor(tmp_path)
    assert executor._terminate_and_confirm(StuckProcess(), None) is False


# -- output bounds ---------------------------------------------------------


def test_output_and_stderr_are_bounded(tmp_path: Path) -> None:
    result = _executor(tmp_path).execute(
        ExecutionRequest(
            executable=sys.executable,
            args=["-c", "import sys; print('a'*5000); print('b'*5000, file=sys.stderr)"],
            working_dir=str(tmp_path),
            timeout_s=10,
            output_cap=100,
        )
    )
    assert len(result.stdout) <= 100
    assert len(result.stderr) <= 100
    assert result.output_truncated is True
