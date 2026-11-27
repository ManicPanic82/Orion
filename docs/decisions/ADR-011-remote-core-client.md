# ADR-011: Remote Core client mode

## Status

Accepted 2026-11-26.

## Context

Phase 2 requires the Workstation to be a client of an independently running
Orion Core: closing the UI must not stop Core, and the UI must be able to
disconnect and reconnect without losing authoritative state. The integrated
build embedded `OrionCore` inside `CoreStateProvider`, which made the UI the
de facto owner of Core's lifetime.

## Decision

- Keep embedded mode as the default for back-compatibility and isolated runs.
- Add an explicit `--core-mode remote` Workstation mode. In this mode the UI
  talks to a standalone Core process through a typed loopback API client using
  a bearer token read from `<data-dir>/core.token` and a port read from
  `<data-dir>/core.port`.
- Add `GET /snapshot` and `GET /events?after=&limit=` endpoints. Events remain
  notifications with bounded in-memory history and explicit gap detection;
  the SQLite/authoritative Core state is reloaded from `/snapshot` on reconnect.
- Require idempotency keys for retryable POSTs; never replay a non-idempotent
  POST blindly. The UI provides `request_id` for objective submission.
- Pages that require in-process service objects (Model Manager, Projects,
  System Monitor, Experience & Learning) render an honest `UNAVAILABLE` page
  in remote mode rather than fabricated state or a misleading "planned" page.

## Consequences

- Core can run with `python -m orion.core` and outlive the Workstation.
- Token files are plaintext with an owner-mode attempt; same-user local
  processes remain a documented residual risk (no DPAPI/Credential Manager
  integration yet). Do not run Core elevated.
- Event history is in-memory and resets on Core restart; gaps are reported,
  not invented. Resync is poll-based HTTP pagination, not a push stream.
- The standalone Core holds an OS-level exclusive lock on `<data-dir>/core.lock`
  before touching token/port files. A second Core exits clearly instead of
  overwriting the handshake. Embedded Core remains guarded by the Workstation's
  single-instance mutex.
- `orion-core` and `orion-workstation` are registered as console scripts (reinstall
  the editable package to expose them); `python -m orion.core` remains supported.
