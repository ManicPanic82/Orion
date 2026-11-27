# Phase 12 Handoff — Main-agent Delegation

Phase: 12

## Validation

- `.\.venv\Scripts\python.exe -m pytest` → 243 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.

## Status update (2026-11-22, integration acceptance)

This handoff covers the delegation adapter contract only (mock adapter).
There is no production caller wiring delegation into the resident agent yet.

See `docs/implementation/INTEGRATION_ACCEPTANCE_REPORT.md` for the integrated
status of Phases 11–15: subsystem integration is outstanding and the README
claim "all targeted phases implemented" is not a product claim.

## Integration update (2026-11-27)

- Added the Delegation page and Qt-free `DelegationViewModel`: it displays
  recorded handoffs, statuses and bounded result metadata, never prompts or
  permission contexts. It reports `MOCK` for the default labelled provider and
  `UNAVAILABLE` when no manager is connected.
- Core composition wires `DelegationManager`. `RealDelegationProvider` is a
  gateway-bound, transport-injected boundary: handoffs inherit the local
  decision and returned work is not accepted without an explicit verifier.
- No external main agent, transport or scope was configured or tested.

Verification: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_delegation.py tests/unit/test_real_provider_boundaries.py tests/unit/test_phase_uis_viewmodels.py tests/qt/test_phase_uis_pages.py` → all passed;
full suite → **619 passed**; ruff clean. External-agent behaviour remains
unvalidated. See ADR-012.