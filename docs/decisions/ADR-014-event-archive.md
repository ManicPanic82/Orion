# ADR-014: Durable event archive, authoritative state unchanged

## Status

Accepted 2026-11-27.

## Context

Core events are notifications used by the UI for the activity console and by
reconnecting clients to detect gaps. The in-memory bounded ring loses history
on Core restart. Reconnect correctness must not depend on an incomplete event
buffer, and SQLite task/approval/profile stores remain the source of truth.

## Decision

- Add `orion.core.event_archive.EventArchive`, a versioned SQLite archive
  (`<data-dir>/events.db` for standalone Core) with WAL, transactional
  append, a primary-key sequence and a unique event id.
- `EventStream` accepts an optional archive. When configured, accepted events
  are appended under the same lock that assigns their sequence; sequence
  numbering continues from the archive after a restart. Exact duplicate ids
  are no-ops; conflicting ids/sequences and write failures raise typed errors
  so a configured archive never silently drops an event.
- Payloads are redacted before storage: secret-like keys and raw prompt text
  become `[REDACTED]`.
- `since()`/gap semantics and the `/events` API remain in-memory and unchanged.
  The archive is for durable notification history, diagnostics and export,
  **not** a second authoritative store and not a resync buffer.
- Embedded Core remains in-memory unless an archive is explicitly injected.

## Consequences

- Standalone Core retains an append-oriented history across restarts; a client
  still reloads `/snapshot` on reconnect and treats events as at-least-once
  notifications.
- Archive schema is namespaced (`event_archive_schema_migrations`) so it
  cannot collide with the other stores' migration tables.
- Events are never treated as proof that an objective succeeded.

## Security/privacy impact

Raw prompts, tokens and credentials are redacted before being written. The
archive can still contain bounded metadata (event type, task ids, states), so
it stays inside the application data directory.

## Migration implications

New optional file for standalone Core only. No migration of existing stores.

## References

`src/orion/core/event_archive.py`, `src/orion/core/events.py`,
`src/orion/core/service.py`, `src/orion/core/__main__.py`, ADR-007,
ADR-011.
