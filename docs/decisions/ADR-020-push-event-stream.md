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
2. In **remote mode**, the Core API serves `GET /events/stream` as Server-Sent
   Events, authenticated with the same bearer token. Frames carry the event
   sequence as the SSE `id`, `?after=<cursor>` resumes, a `gap` frame means the
   retained history no longer covers the cursor, and a 1-second comment
   heartbeat bounds stop latency and detects a dead peer. The provider consumes
   it on a daemon thread and reconnects from its cursor with capped exponential
   backoff.
3. The Command Centre treats an event as a **notification** and reloads the
   authoritative snapshot. Events never become the source of truth for tasks,
   approvals or memory.
4. Because notifications arrive on a Core publishing or stream thread, the page
   marshals them onto the GUI thread with a Qt signal before touching widgets.
5. The 2-second timer is kept only as an explicit **bounded fallback** when a
   real subscription is unavailable (test doubles or a failed subscription). It
   is stopped when push succeeds. A stream outage is reported through the same
   notification path, so the UI still refreshes and shows the warning.
6. Core publishes task lifecycle notifications (`task.queued`,
   `task.approved`, `task.rejected`, `task.cancelled`, `task.updated`) using
   only safe identity fields. The completion notification is a worker
   done-callback, so task execution does not depend on the UI polling.

## Alternatives considered

- **Keep polling as the primary path.** Rejected: higher latency and constant
  work regardless of change.
- **Resume SSE by closing the socket from another thread.** Rejected on
  Windows: closing a response does not interrupt a blocked `recv`, so stop is
  bounded by the heartbeat instead.
- **Render tasks directly from events.** Rejected: events are notifications
  with at-least-once delivery; the durable task ledger stays authoritative.

## Consequences and trade-offs

- Embedded and remote UI updates are near-immediate and do no work while idle.
- Remote mode no longer polls while the stream is healthy. Each client holds one
  loopback connection and the server writes one comment per second per idle
  stream.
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
