# Phase 8 Handoff — Orion Evolution Learning Pipeline

Phase: 8

## Scope

Implemented learning pipeline:
- Eligibility selection from reviewed experiences.
- Dataset builder with provenance and checksum.
- Immutable dataset versions and train/eval split.
- Mock trainer connector and training run tracking.
- Candidate evaluation.
- User-approved promotion and rollback metadata.

## Status update (2026-11-26, post-review repair)

`MockTrainerConnector` is explicitly labelled `is_mock`, `LearningManager`
exposes that flag, and the Experience & Learning page states that training runs
and metrics are simulated. Datasets, runs, evaluations and promotions remain
in-memory; a real trainer connector is still outstanding.

## Validation

- `.\.venv\Scripts\python.exe -m pytest` → 212 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.