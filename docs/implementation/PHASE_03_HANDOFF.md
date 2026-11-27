# Phase 3 Handoff — Model Manager and Model Profiles

Branch: `phase-3-model-manager` (not pushed, not merged)
Phase: 3

## Scope

Implemented the Model Manager and Model Profile vertical slice:
- Versioned profile schema and manifest validation.
- Profile references for base model, adapter, and tokenizer.
- Adapter requirement states: none, optional, required.
- Model host protocol and explicitly labelled mock host.
- Compatibility validation and approved-root path checks.
- In-memory and JSON profile repositories.
- Atomic load/unload lifecycle with cleanup on partial failure.
- Health-check inference before READY.
- Profile switching and unload.
- Broad import-path aliases for likely subsystem names.

## Files

- `src/orion/models/` canonical package.
- Alias packages: `src/orion/model/`, `model_manager/`, `model_host/`, `profiles/`, `model_profiles/`.
- `src/orion/core/supervisor.py` default restart budget corrected.
- Tests: `tests/unit/test_model_profile.py`, `test_model_host.py`, `test_model_manager.py`.

## Validation

- `.\.venv\Scripts\python.exe -m pytest` → 168 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.
- `.\.venv\Scripts\python.exe scripts\smoke_launch.py` → launched successfully.

## Known limitations

- Model Manager is domain-level in this phase; no dedicated UI page yet.
- No real inference backend or hardware validation; mock host only.
- Profile persistence uses JSON repositories; SQLite migrations remain a later phase.
- UI remains a client of mock state; Core client wiring is deferred.

## Integration update (2026-11-27)

The historical limitations above describe the original phase branch. Current state:

- The Model Manager page is wired to real Core state. A labelled mock profile is
  registered only when the host is itself a mock; a real host never receives it.
- `ModelPlanner` and `RealLocalModelHost` are opt-in, availability-checked
  boundaries behind injected callables. `probe_local_backend` remains
  conservative: module presence alone never becomes an availability claim, and
  all hardware validation markers stay `unvalidated` (ADR-015).
- Import-order regression fixed: model host adapters import `orion.core.health`
  at call time, so `import orion.models` works before `import orion.core`.
- No inference backend, adapter, CUDA package or GPU compatibility was tested.

Verification: full suite `.\.venv\Scripts\python.exe -m pytest -q` → **619 passed**;
`.\.venv\Scripts\python.exe -m ruff check .` → all checks passed. See
`docs/implementation/TESTING.md` and ADR-012/ADR-015.