# Phase 10 Handoff — Windows Automation

Phase: 10

## Scope

Implemented Windows automation:
- Typed execution requests and results.
- Approved roots and path escape protection.
- Process execution with timeout, cancellation, output cap, redaction.
- PowerShell encoded command helper.
- Permission-gated execution.
- Dry-run support.

## Validation

- `.\.venv\Scripts\python.exe -m pytest` → 226 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.

## Integration update (2026-11-27)

- A default-deny `AutomationService` facade is composed in Core but stays `None`
  until an approved-root list and executable allowlist are configured.
- `<data-dir>/providers.json` now provides a validated, versioned surface for
  those roots/executables. Paths must be absolute and existing, executables must
  be inside a root, and unrestricted shells are rejected. These checks are in
  addition to the `PermissionGateway` decision for every execution.
- The Automation page remains read-only; it reports unconfigured state honestly.

Verification: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_automation_wiring.py tests/unit/test_provider_configuration.py tests/unit/test_automation.py` → all passed;
full suite → **619 passed**; ruff clean. No real command was authorised or run.
See ADR-012 and Configuration Policy §8.2.