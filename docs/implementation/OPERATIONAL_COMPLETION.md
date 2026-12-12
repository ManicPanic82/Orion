# Orion Operational Completion

Status: active implementation branch, not release-ready.

This branch is stacked on `feature/orion-resident-intelligence-completion`.
It preserves the earlier draft PR and focuses on making resident-intelligence
features observable and operational without weakening fail-closed behaviour.

## Changes in this pass

- Automatic routing checks whether cached per-GPU telemetry is no older than
  30 seconds. If a GPU-routable profile exists and no fresh sample is present,
  it requests a non-blocking telemetry refresh from `HardwareManager`.
- The refresh runs on a daemon worker and is deduplicated while in flight.
  Conversation generation does not wait for PowerShell or nvidia-smi. Until a
  fresh sample is recorded, the router safely declines to change models and
  keeps the currently active model.
- The Memory page identifies the active retrieval embedder. It explicitly
  labels `hashed-ngram-v1` as lexical-fuzzy retrieval, not semantic embeddings,
  and shows embedding errors without disabling ordinary text retrieval.
- Unit and Qt coverage verifies on-demand refresh behaviour and visible
  embedding-provider disclosure.

## Not claimed complete

- No real model benchmark records have been generated on the target workstation.
- No production model profiles have been populated with verified routing
  metadata or GPU UUID assignments.
- No external delegation transport, real trainer/evaluator, microphone/audio
  engine, or gaming adapter is supplied by this branch.
- Local semantic embeddings remain opt-in and require a configured compatible
  loopback embedding service.
- A non-blocking telemetry refresh may not complete before the current
  conversation turn. In that case Orion retains the active model; a later turn
  can use the fresh measurement.
- Windows workstation acceptance tests are still required.

## Acceptance rule

A feature is operational only when its real provider is configured, its
application path is wired, its state is visible to the operator, and its
end-to-end acceptance checks pass. Passing CI alone does not satisfy the
hardware, voice, trainer, or external-delegation acceptance criteria.
