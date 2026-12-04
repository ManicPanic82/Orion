# Push event and memory-scope validation

Date: 2026-12-04
Environment: Windows, embedded Core, offscreen Qt, mock model host (no external
model required for this check).

## Push event stream

Command (from the repository root):

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe C:\Users\Richard\AppData\Local\Temp\opencode\orion_push_check.py
```

Observed:

```text
push_subscribed=True
poll_timer_active=False
task_visible_without_manual_refresh=True
event_types=['core.started', 'objective.submitted']
```

The task was created directly on the Core (`accept_objective`), outside the
page. The page had no refresh call after that mutation; the row appeared only
because the Core event was pushed to the Command Centre and the page reloaded
the authoritative snapshot. The 2-second poll timer was not running.

## Remote push event stream (SSE)

`GET /events/stream` now serves the same events as Server-Sent Events, so the
remote Workstation no longer needs the 2-second poll. Verified with the real
loopback server and client:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit/test_core_event_stream.py -q
```

Observed: `6 passed`. Covered:

- An unauthenticated stream request is rejected with `401`.
- A published event reaches a connected client and the reader stops cleanly.
- A server `stop()` terminates an open stream.
- A `gap` frame advances the cursor.
- The remote provider pushes a real Core event to its listener without polling.
- A failing stream is reported to the listener once and retried.

## Memory scope exclusion

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit/test_memory_viewmodel.py tests/qt/test_memory_page.py -q
```

Observed: `45 passed`.

Covered:

- Exclude/include a scope from the Memory page.
- Excluded scope is reported by the snapshot and honoured by the manager.
- Settings persist across manager instances (`memory_settings.json`).
- A corrupt settings file fails closed (capture paused, no exclusions).
- Empty scope and missing manager produce clear messages.

## Full suite and lint

```text
913 passed in 155.10s
ruff: All checks passed
```

## Notes and limits

- Push is implemented for embedded mode and remote mode (SSE). Remote is
  verified against a real loopback server and client; the 2-second poll remains
  only for test doubles or a failed subscription.
- An SSE stream stop is bounded by the 1-second heartbeat because Windows does
  not interrupt a blocked `recv` when another thread closes the response.
- Task completion notifications are best-effort; the durable task ledger
  remains authoritative.
- Credential Manager is preferred for newly created standalone Core tokens;
  existing DPAPI/plaintext files remain readable (ADR-021). The live ctypes
  round trip was verified on this workstation: `round_trip_ok=True`,
  `cleanup=deleted`, `verified_absent=True`.
