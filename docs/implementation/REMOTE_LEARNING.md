# Remote learning access

The Experience & Learning page now works when the Workstation is a remote client
of a separately running Orion Core. Previously the destination was replaced by
`UnavailablePage` in remote mode.

## Core API endpoints

All require the standard bearer token and loopback binding.

| Method | Path | Purpose |
|---|---|---|
| GET | `/learning/state` | Trainer state (`MOCK`/`REAL`/`UNAVAILABLE`), detail, counts |
| GET | `/learning/experiences` | Redacted experience records for review display |
| GET | `/learning/datasets` | Dataset manifests (no example payloads) |
| GET | `/learning/runs` | Training runs |
| GET | `/learning/runs/{id}` | Refresh one run from the trainer and return it |
| POST | `/learning/runs/{id}/cancel` | Cancel a run and return the reported state |
| GET | `/learning/evaluations` | Evaluation results |
| GET | `/learning/promotions` | Promotion records |

A missing run is `404 learning_run_not_found`; a trainer failure is
`409 learning_run_conflict` carrying the bounded real error.

## Workstation adapters

`orion.ui.remote_learning` provides:

- `RemoteLearningGateway`: implements the learning-manager surface the page
  uses for reads and run lifecycle (`list_datasets`, `list_runs`,
  `list_evaluations`, `list_promotions`, `refresh_run`, `cancel_run`,
  `trainer_status`). Dataset listings are manifest summaries, so training
  examples never cross the API just to render a count.
- `RemoteExperienceRecorder`: reconstructs redacted `Experience` records.

Mutations the API does not expose yet (build dataset, submit training, evaluate,
promote, experience review/redact) raise `RemoteLearningUnsupported`; the page
disables those controls and says so. Run refresh and cancel stay enabled.

`MainWindow` now constructs the page for remote providers instead of an
unavailable placeholder.

## Evidence

- `tests/unit/test_core_api_client.py` covers the API round-trip: state,
  experiences, dataset manifest, runs, run status, cancel and the 404 path.
- `tests/qt/test_remote_learning_page.py` starts a real Core, builds a remote
  `MainWindow`, verifies the page is usable, refreshes and cancels a run through
  the typed adapter, and checks unsupported mutations fail with the typed error.
- Embedded behaviour remains covered by `tests/qt/test_experience_learning_trainer.py`.

## Not exposed remotely yet

Dataset building, training submission, candidate evaluation/promotion and
experience review mutations. They remain available in embedded mode and fail
closed with the typed error remotely rather than pretending to succeed.
