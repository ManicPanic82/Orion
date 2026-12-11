# Unsloth trainer integration

Orion's real learning path can drive the locally installed Unsloth CLI. The
adapter is `orion.learning.unsloth_transport.UnslothTrainerTransport`, a transport
callable consumed by `RealTrainerConnector`. It never imports Unsloth into
Orion's interpreter and never fabricates a training result.

The Unsloth source repository is **not** vendored into Orion: the adapter talks to
the user's installed CLI (`unsloth train`), so upgrades of Unsloth do not require
an Orion change and no third-party tree is copied into this project.

## Enabling it

In the Workstation, open **Settings → Trainer** and fill in:

| Field | Meaning |
|---|---|
| Base model | Hugging Face id or local model path. An empty value keeps the trainer unavailable. |
| Unsloth executable | Optional CLI path. Blank auto-discovers `%USERPROFILE%\.unsloth\studio\bin\unsloth.exe`, then `unsloth` on `PATH`. |
| Run output directory | Optional artifact root. Blank uses `<data-dir>\unsloth_runs`. |

The values are non-secret and persisted in the versioned `settings.json`. They are
applied when the Workstation starts its embedded Core; restart Orion after saving.

A separately running Core does not read the Workstation's UI settings. Configure
it with its own environment instead:

| Environment variable | Meaning |
|---|---|
| `ORION_UNSLOTH_MODEL` | Base model id or local model path. Setting it is the explicit opt-in for real training. |
| `ORION_UNSLOTH_EXE` | Optional CLI path. |
| `ORION_UNSLOTH_OUTPUT_DIR` | Optional root for run artifacts. |

`OrionCore` reads these when it composes default services, so launching the
Workstation with `ORION_UNSLOTH_MODEL` set also makes the Experience & Learning
page report `Trainer connected`. Without either configuration the page reports
`Trainer UNAVAILABLE` and disables submission; no mock is substituted.

## What happens on submit

1. `LearningManager` validates the dataset and creates a `TrainingRun`.
2. `RealTrainerConnector` asks the transport to start `unsloth train`.
3. The transport resolves the dataset:
   - `run.config["dataset_path"]` when provided, else
   - an injected `dataset_resolver(run)`, else
   - the durable `LearningStore` database, rendered as Unsloth
     `conversational` JSONL (`{"conversations": [{"role", "content"}, ...]}`).
4. The CLI runs as a background process with its log in
   `<output-dir>\trainer.log`; the run is reported `running`.
5. "Refresh run" polls the real process: `completed` only on exit code 0 (with
   the artifact directory and metrics parsed from the log), `failed` with the
   exit code otherwise. "Cancel run" terminates the process tree and records
   `cancelled`.

Metrics come only from recognised, finite `name=value` pairs in the real log.
An empty metric set is reported as empty rather than invented.

## Validated command

The adapter's command builder was checked against the installed Unsloth CLI with
`--dry-run` (no training started, no GPU work):

```text
unsloth.exe train --model unsloth/Qwen2.5-0.5B-Instruct \
  --local-dataset <tmp>\dataset.jsonl --format-type conversational \
  --output-dir <tmp>\runs\dry-run-1 --max-steps 1 --dry-run
exit: 0
training:
  max_seq_length: 2048
  load_in_4bit: true
  output_dir: <tmp>\runs\dry-run-1
  max_steps: 1
```

## Tests

`tests/unit/test_unsloth_transport.py` replaces the CLI with a deterministic
Python script and covers submit/status/metrics, cancellation, dataset rendering,
missing model/dataset failures, connector round-trips and environment
composition. Real GPU training is user-initiated and is not claimed by tests.

## Limits

- Model download/loading, GPU memory and adapter quality belong to Unsloth and the
  selected model; Orion reports the process outcome, not a benchmark.
- Only one training process per run id is accepted.
- The run buttons poll explicitly; there is no background trainer daemon.
