# ADR-017: Approval-driven capability execution

- Status: Accepted for the current vertical slice
- Date: 2026-11-27
- Decision owners: Orion product owner and engineering

## Context

Resident AI can produce structured capability plans and the executor already routes side effects through the Permission Gateway. Running a freshly generated plan immediately leaves the user no opportunity to inspect model-proposed parameters. This is especially unsafe because planners and their structured output are untrusted.

## Decision

Persist validated plans in `awaiting_approval`. The UI displays all capability IDs, inputs, trusted risk classifications, dependencies and expected outcomes. The user must approve the currently displayed plan hash before Core queues execution, or reject it. The hash covers the objective, plan content, input schemas, capability versions, resource/scope declarations, idempotency, risk and availability. Execution rechecks the hash and trusted capability policy before each step.

Approval also creates short-lived, one-time Permission Gateway approvals explicitly bound to task, step, arguments, action, resource and scope. These are not persistent grants and do not alter autonomy mode. A changed plan or capability policy requires review again. Rejection is terminal. Existing uncertain execution and cancellation rules remain authoritative.

## Consequences

- Submission returns a durable task before planning and execution; plan generation runs in a Core worker.
- Task states and API payloads include proposal and approval metadata.
- The Command Centre owns plan review and presents approve-and-run and reject controls in both embedded and remote modes.
- The current capability registry contains mock handlers only. This decision does not authorize or claim real external side effects.
- Users can approve only the whole validated plan in this slice; per-step approval, plan editing, capability implementation, and real side effects are deferred.

## Validation

Regression tests cover duplicate execution, task isolation, pre-start cancellation, executor timeout uncertainty, approval digest binding, rejection, remote API approval and UI responsiveness. On the current Windows workspace, `python -m pytest -q` passed (772 tests), `python -m ruff check .` passed, and the offscreen Command Centre launch smoke saved a 1440×900 screenshot. Registered capability handlers are still mocks; this ADR establishes the permission gate and review workflow but does not validate real external side effects.
