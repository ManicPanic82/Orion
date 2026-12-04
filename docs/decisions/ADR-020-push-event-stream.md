# ADR-020: Push event stream for the Workstation UI

- **Status:** Accepted
- **Date:** 2026-12-04

## Context

The Command Centre refreshed Core state on a fixed 2-second timer. That added
latency to task progress, performed work when nothing changed, and made the UI
look like the owner of state polling rather than a client of Core.

Core already exposes an `EventStream` with a stable `event_id`, monotonic
`sequence`, bounded in-memory history for resync, duplicate tolerance and an
optional durable archive. It was used by the remote API and the scheduler, but
the embedded UI did not subscribe to it.

## Decision

1. In **embedded mode**, the Workstation subscribes to Core's `EventStream`
   through `CoreStateProvider.subscribe_events()`. The provider backfills
   retained events, dedupes by `event_id`, and forwards new events to the
   subscriber.
2. The Command Centre treats an event as a **notification** and reloads the
   authoritative snapshot. Events never become the source of truth for tasks,
   approvals or memory.
3. Because notifications arrive on the Core publishing thread, the page
   marshals them onto the GUI thread with a Qt signal before touching widgets.
4. The 2-second timer is kept only as an explicit **bounded fallback** when a
   real subscription is unavailable: remote mode (no streaming transport yet),
   test doubles, or a failed subscription. It is stopped when push succeeds.
5. Core publishes task lifecycle notifications (`task.queued`,
   `task.approved`, `task.rejected`, `task.cancelled`, `task.updated`) using
   only safe identity fields. The completion notification is a worker
   done-callback, so task execution does not depend on the UI polling.

## Alternatives considered

- **Keep polling as the primary path.** Rejected: higher latency and constant
  work regardless of change.
- **Add SSE/WebSocket to the remote API now.** Deferred: it needs a streaming
  server, reconnect policy and authentication tests. The bounded poll remains
  an honest fallback until that exists.
- **Render tasks directly from events.** Rejected: events are notifications
  with at-least-once delivery; the durable task ledger stays authoritative.

## Consequences and trade-offs

- Embedded UI updates are near-immediate and do no work while idle.
- Remote mode still polls at 2 seconds and is labelled as the fallback.
- A notification failure must not fail a task. Publishing is best-effort on the
  notification path; the task ledger has already been written.
- Duplicate event delivery is tolerated by `event_id`; consumers may see a
  redundant refresh, never a duplicated task.
- Event history and the UI event list are bounded.

## Security and privacy

Event payloads are described with a small allowlist of safe fields
(`task_id`, `objective_id`, `state`, `capability_id`, `status`). Raw prompts,
memory content and credentials are not copied into the UI event list.

## Migration implications

None. There is no schema or configuration change. Existing remote clients keep
the snapshot/event-cursor resync contract defined in ADR-011 and ADR-014.
