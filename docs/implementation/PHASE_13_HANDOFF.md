# Phase 13 Handoff — Capability Expansion and Adaptive Workflows

Phase: 13

## Validation

- `.\.venv\Scripts\python.exe -m pytest` → 243 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.

## Status update (2026-11-22, integration acceptance)

This handoff covers the capability registry/workflow primitives.

See `docs/implementation/INTEGRATION_ACCEPTANCE_REPORT.md` for the integrated
status of Phases 11–15: subsystem integration is outstanding and the README
claim "all targeted phases implemented" is not a product claim.

## Integration update (2026-11-27)

- **Workflow state is now durable.** `SQLiteWorkflowStore` (schema version 1,
  namespaced migrations) persists reviewed procedures, goals, triggers, goal
  budgets, append-oriented authorisation records and daily briefings in
  `orion.db`. A new manager restores exact review state and consumed budgets;
  a corrupt store fails closed instead of silently resetting revoked reviews.
- Enforcement is unchanged: actions still pass through the `PermissionGateway`,
  budgets/scopes/stop controls still apply, and authorisations are explicitly
  `simulated=True` because no capability is invoked.
- Core composes the store by default; in-memory `WorkflowManager` remains
  available when no store is injected.

Verification: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_workflow_store.py tests/unit/test_workflows.py tests/unit/test_workflow_enforcement.py` → all passed;
full suite → **619 passed**; ruff clean. No schedule fired in real time and no
external side effect was executed.