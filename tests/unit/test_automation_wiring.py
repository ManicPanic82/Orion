"""Tests for production automation wiring and its audit surface."""

from __future__ import annotations

import json
import sys

import pytest

from orion.automation import (
    AutomationConfig,
    CommandProfile,
    ExecutionRequest,
    IdempotencyClass,
    create_automation_service,
)
from orion.permissions import AutonomyMode, PermissionGateway, PermissionGrant


def _gateway(*, allow: bool) -> PermissionGateway:
    gateway = PermissionGateway(mode=AutonomyMode.INDEPENDENT if allow else AutonomyMode.SUPERVISED)
    if allow:
        gateway.add_grant(
            PermissionGrant(
                capability_id="automation.execute",
                action="automation.execute",
                resource="*",
                scope="*",
            )
        )
    return gateway


def _config(tmp_path, *, allow: bool) -> AutomationConfig:
    return AutomationConfig(
        approved_roots=[str(tmp_path)],
        allowed_executables={sys.executable},
        permission_gateway=_gateway(allow=allow),
    )


def test_factory_is_default_deny(tmp_path) -> None:
    with pytest.raises(ValueError, match="default deny"):
        create_automation_service(AutomationConfig())
    with pytest.raises(ValueError, match="allowed_executables"):
        create_automation_service(
            AutomationConfig(
                approved_roots=[str(tmp_path)],
                allowed_executables=set(),
                permission_gateway=_gateway(allow=True),
            )
        )


def test_unrestricted_shell_is_rejected(tmp_path) -> None:
    for shell in ("cmd.exe", "powershell.exe", "pwsh.exe", "bash"):
        with pytest.raises(ValueError, match="shell executables"):
            create_automation_service(
                AutomationConfig(
                    approved_roots=[str(tmp_path)],
                    allowed_executables={shell},
                )
            )
    service = create_automation_service(_config(tmp_path, allow=True))
    assert not hasattr(service, "run_powershell")
    assert service.approved_roots == (str(tmp_path.resolve()),)


def test_approved_command_executes_and_is_audited(tmp_path) -> None:
    service = create_automation_service(_config(tmp_path, allow=True))
    result = service.run(sys.executable, ["-c", "print('orion-ok')"])
    assert result.exit_code == 0
    assert "orion-ok" in result.stdout

    audit = service.audit_records()
    assert len(audit) == 1
    assert audit[0].outcome == "completed"
    assert audit[0].executable == sys.executable
    assert audit[0].redacted is True
    assert "env" not in audit[0].as_dict()


def test_denied_command_never_starts(tmp_path) -> None:
    marker = tmp_path / "must-not-exist.txt"
    service = create_automation_service(_config(tmp_path, allow=False))
    with pytest.raises(PermissionError):
        service.run(
            sys.executable,
            ["-c", f"open(r'{marker}', 'w').write('ran')"],
        )
    assert not marker.exists()
    assert service.audit_records()[0].outcome == "denied"


def test_working_directory_escape_blocked(tmp_path) -> None:
    service = create_automation_service(_config(tmp_path, allow=True))
    with pytest.raises(ValueError, match="outside approved roots"):
        service.run(sys.executable, ["-c", "print('x')"], working_dir=str(tmp_path / ".."))
    assert service.audit_records()[0].outcome == "error"


def test_unallowlisted_executable_rejected(tmp_path) -> None:
    service = create_automation_service(_config(tmp_path, allow=True))
    with pytest.raises(ValueError, match="not allowlisted"):
        service.run("definitely-not-allowlisted.exe", ["--help"])
    assert service.audit_records()[0].outcome == "error"


def test_audit_never_stores_environment_secrets(tmp_path) -> None:
    service = create_automation_service(_config(tmp_path, allow=True))
    service.run(sys.executable, ["-c", "print('done')"], env={"MY_TOKEN": "abc123-secret"})
    assert "abc123-secret" not in json.dumps([item.as_dict() for item in service.audit_records()])


def test_run_profile_uses_registered_profile(tmp_path) -> None:
    config = _config(tmp_path, allow=True)
    config.profiles = [
        CommandProfile(
            profile_id="python-print",
            name="Print a value",
            executable=sys.executable,
            args=["-c", "print('from-profile')"],
            timeout_s=10,
            idempotency=IdempotencyClass.IDEMPOTENT,
        )
    ]
    service = create_automation_service(config)
    result = service.run_profile("python-print")
    assert result.exit_code == 0
    assert "from-profile" in result.stdout
    assert service.audit_records()[0].outcome == "completed"
    with pytest.raises(KeyError, match="command profile not found"):
        service.run_profile("unknown")


def test_dry_run_is_audited_without_execution(tmp_path) -> None:
    service = create_automation_service(_config(tmp_path, allow=True))
    result = service.execute(
        ExecutionRequest(executable=sys.executable, args=["-c", "print('x')"], dry_run=True)
    )
    assert result.stdout == "dry run"
    assert service.audit_records()[0].outcome == "completed"
