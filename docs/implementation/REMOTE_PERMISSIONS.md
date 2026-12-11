# Remote permission access

The Workstation can now inspect and operate the Permission Gateway when it runs
as a remote client of a separate Orion Core process. Previously the Approvals
page degraded to `UNAVAILABLE` in remote mode because it could only reach an
in-process gateway.

## Core API endpoints

All endpoints require the same bearer token and loopback binding as the rest of
the Core API.

| Method | Path | Purpose |
|---|---|---|
| GET | `/permissions/state` | Gateway autonomy mode, emergency pause, audit count |
| GET | `/permissions/approvals` | Every approval request, as its validated payload |
| GET | `/permissions/grants` | Every permission grant |
| GET | `/permissions/audit?limit=N` | Bounded audit page (1-500, newest records) |
| POST | `/permissions/approvals/{id}/approve` | Approve a pending, unexpired request |
| POST | `/permissions/approvals/{id}/deny` | Deny a pending, unexpired request |
| POST | `/permissions/approvals/{id}/revoke` | Revoke an approval |
| POST | `/permissions/grants/{id}/revoke` | Revoke a grant |

Approval actions are guarded against replay: an unknown id is `404`, and an
expired or already-decided request is `409` rather than being approved twice.
The gateway remains the only decision authority; the API adds no policy.

## Workstation side

- `CoreApiClient` exposes typed methods for each endpoint.
- `orion.ui.remote_permission_gateway.RemotePermissionGateway` presents the same
  duck-typed surface the Approvals view model already used
  (`list_approvals`, `list_grants`, `audit_trail`, `approve`, `deny`,
  `revoke_approval`, `revoke_grant`, `mode`, `paused`).
- `CoreStateProvider.permission_gateway` returns the real in-process gateway in
  embedded mode and the remote adapter in remote mode, so the page code is
  unchanged.

## Evidence

`tests/unit/test_core_api_client.py` covers the client round-trip, replayed
approval rejection, missing approval, bounded audit query and the view-model
snapshot. `tests/qt/test_remote_permissions_page.py` starts a real Core, connects
a remote provider, renders the Approvals page, and approves a request through
the API.

## Still embedded-only

Pages that need other in-process services (Experience & Learning, Voice,
Delegation, Gaming) still require matching API surfaces before they can work
remotely. They continue to report `UNAVAILABLE` with a reason instead of
invented state.
