# Remote delegation access

The Delegation page now works when the Workstation is a remote client of a
separate Orion Core. Previously the destination was replaced by
`UnavailablePage` in remote mode.

## Core API endpoints

Authenticated loopback endpoints:

| Method | Path | Purpose |
|---|---|---|
| GET | `/delegation/state` | Provider descriptor (`MOCK`/real), health, task count |
| GET | `/delegation/tasks` | Recorded handoffs |
| GET | `/delegation/tasks/{id}` | Poll progress from the provider |
| POST | `/delegation/tasks/{id}/cancel` | Cancel a handoff |
| GET | `/delegation/tasks/{id}/verification` | Verify a completed result |
| POST | `/delegation/tasks` | Submit a handoff (permission-gated by the provider); accepts an `approval_id` bound to the exact handoff |

Responses deliberately omit the handoff payload and permission context: the
external agent inherits Orion's gateway decision, and a remote caller can never
supply its own permission context. Permission, availability and transport errors
are returned as `409` with the provider's typed error code; an unknown handoff is
`404 delegation_not_found`.

## Workstation adapter

`orion.ui.remote_delegation.RemoteDelegationManager` implements the manager
surface `DelegationViewModel` uses (`provider`, `health`, `list_tasks`, `get`,
`progress`, `cancel`, `verify_result`). It reconstructs typed `DelegationTask`
records and never invents a task. `MainWindow` builds the real page in remote
mode with `DelegationViewModel(RemoteDelegationServices(...))`.

## Evidence

- `tests/unit/test_core_api_client.py` covers the API: state with a mock
  provider, empty and populated task lists, submit, progress, verification,
  cancel, the 404 path, and permission denial for the default real provider.
- `tests/qt/test_remote_delegation_page.py` starts a real Core, records a
  handoff, builds a remote `MainWindow`, and verifies the Delegation page lists
  it as a MOCK provider task.
- Embedded view-model/page tests continue to cover the in-process path.

## Limits

The page remains read-only by design; submitting, cancelling or approving work
from the UI is a separate actionability decision. Microphone-independent
delegation transport quality still depends on the configured main-agent
transport.
