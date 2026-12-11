# Autonomy policy integration

`orion.autonomy.AutonomyPolicy` is now the single autonomy policy. It is
persisted in the Permission Store and enforced; it is no longer a parallel,
unused model beside `PermissionGateway`.

## One policy, one projection

- `PermissionStore` persists the policy in the `permission_policy` table (one row).
  `PermissionGateway(policy=...)` applies an explicit policy and persists it;
  otherwise the stored policy is restored on startup.
- `PermissionGateway.autonomy_policy` returns the active policy.
- When a policy exists, `PermissionGateway.mode` is derived from its level:

| Policy level | Gateway mode |
|---|---|
| `MANUAL` | `RESTRICTED` |
| `ASSISTED` | `ASSIST` |
| `LIMITED` | `SUPERVISED` |
| `SUPERVISED` | `SUPERVISED` |

`INDEPENDENT` is never derived: it is an explicit grant-only posture that a
policy cannot silently grant.

## Enforcement

- **Execution time (Permission Gateway):** `evaluate_autonomy` runs before any
  grant or mode-based decision.
  - `approval_required_capabilities` returns `REQUIRE_APPROVAL` unless an
    approval accompanies the request.
  - `MANUAL` returns `REQUIRE_APPROVAL` rather than denying planning outright.
  - Quiet hours and other level limits return `DENY` with the policy reason.
  - Every policy decision is written to the normal audit trail.
- **Plan time (TaskManager):** `evaluate_limits` rejects a plan whose step count
  exceeds `max_task_budget` or whose summed step timeouts exceed
  `max_execution_duration_seconds`. The task manager receives the same policy
  instance from Core composition.

## Configuration and visibility

- `build_default_services(..., autonomy_policy=policy)` sets it at composition;
  the policy survives restarts through the Permission Store.
- `GET /permissions/state` reports the derived mode and the full policy
  (`level`, `display`, limits, quiet hours, approval list).
- `POST /permissions/policy` validates and applies a new policy through the API;
  the typed client method is `CoreApiClient.set_permissions_policy`.
- The Command Centre autonomy card shows the enforced mode and, when set, the
  policy display line.

## Evidence

`tests/unit/test_autonomy_integration.py` covers persistence across restart,
mode derivation, approval-required capabilities, quiet-hour denial, manual
approval, plan budget/duration rejection and Core composition sharing one policy.
`tests/unit/test_core_api_client.py` covers the API policy round-trip and
snapshot display, and `tests/unit/test_core_state_provider.py` covers embedded
reporting.

## Not applied

`retry_count`, `retry_delay_seconds` and `audit_enabled` remain part of the
persisted policy document. Security audit stays always-on by design; retry is a
task-recovery decision and is not silently applied to side-effecting work.
