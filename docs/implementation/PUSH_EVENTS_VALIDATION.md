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

- Push is implemented for embedded mode only. Remote mode keeps the bounded
  2-second poll until a streaming transport exists (ADR-020).
- Task completion notifications are best-effort; the durable task ledger
  remains authoritative.
- Credential Manager is preferred for newly created standalone Core tokens;
  existing DPAPI/plaintext files remain readable (ADR-021).
