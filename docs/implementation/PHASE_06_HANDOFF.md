# Phase 6 Handoff — Persistent Memory

Phase: 6

## Scope

Implemented persistent memory:
- SQLite memory store with migrations.
- Memory record schema with provenance, confidence, sensitivity, scope, validity.
- Memory manager with create/update/delete/search/supersede.
- Exclusion and capture pause controls.
- Secret-like content rejection.
- Backup and restore.
- Model-independent storage.

## Validation

- `.\.venv\Scripts\python.exe -m pytest` → 198 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.

## UI pass (2026-11-27)

- Added the Memory destination (`Phase 6`) and `MemoryPage` wired to
  `CoreServices.memory_manager`; in remote Core mode it renders the honest
  `UnavailablePage`.
- The page performs real reads and user-initiated writes through
  `MemoryViewModel` (Qt-free): create, update, soft delete, permanent delete
  with confirmation, capture pause/resume, and JSON export to a user-chosen path.
- Secret-like content is refused by the manager and reported without echoing it.
- Restore is deliberately not exposed (it overwrites the live store).

Validation:
- `.\.venv\Scripts\python.exe -m pytest -q tests\unit\test_memory_viewmodel.py tests\qt\test_memory_page.py`
  → 33 passed.
- `.\.venv\Scripts\python.exe -m pytest -q` → 652 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.
- `scripts\smoke_launch.py --page memory` → exit 0, live screenshot captured
  (`artifacts/memory-page-live.png`).
