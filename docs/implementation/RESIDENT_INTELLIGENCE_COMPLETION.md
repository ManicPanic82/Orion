# Resident Intelligence Completion

Status: implementation in progress. This document records the additional
resource-aware intelligence primitives introduced on
`feature/orion-resident-intelligence-completion`. It deliberately separates
implemented library functionality from application wiring and live validation.

## Implemented in this branch

### Deterministic model routing

- `orion.models.routing.ModelRouter` selects among caller-supplied candidates.
- Requests include task class, prompt/output token budget, either a single
  selected-device VRAM budget or explicit per-device VRAM budgets, reserved
  VRAM, latency budget, minimum quality and excluded profiles.
- Per-device routing requires a matching GPU UUID on each candidate.
- Candidate eligibility checks health, task support, context capacity, quality,
  latency and per-device VRAM budget.
- GPU profiles require an explicit positive VRAM estimate whenever a live VRAM
  budget is supplied. Unknown is not treated as zero.
- The router prefers a viable GPU candidate over CPU fallback, then prefers
  lower estimated VRAM, latency, higher quality and stable profile ID.
- It never pools VRAM, loads a model, downloads weights or mutates a profile.

The router is integrated with `ModelManager` and the resident conversation
pipeline. `ConversationManager` requests a fresh candidate snapshot before
generation and routes only when profiles explicitly opt in through
`metadata.routing`. Routing metadata must be generated from a validated
`orion.models.benchmark.ModelBenchmark` record, not hand-entered estimates.
The record must match the profile's model identity, revision, exact SHA-256,
backend, quantisation and context coverage. The runtime provider independently
rejects missing, malformed, stale or future-dated benchmark evidence; the
maximum benchmark age is 30 days. Required routing fields are
`supported_tasks`, `device`, `estimated_latency_ms` and `quality_score`;
GPU/hybrid candidates additionally require `gpu_uuid` and a positive
`estimated_vram_mb`. GPU budgets are derived from per-device telemetry no
older than 30 seconds, with a 512 MiB reserve. See
[`MODEL_BENCHMARK_FORMAT.md`](MODEL_BENCHMARK_FORMAT.md) for the artifact
schema and profile attachment process.
Unknown/stale GPU measurements reject that candidate rather than treating
unknown memory as free. If no profile has routing metadata, the existing loaded
model remains in use. If candidates are present but none is eligible, Orion
does not switch models and retains the already loaded model for the turn.
Input-token sizing is a conservative character-based estimate plus a fixed
system-prompt allowance; it is not tokenizer-exact.

Conversation routing now uses `orion.conversations.task_classifier`, a fast,
deterministic classifier for `coding`, `research`, `reasoning`,
`summarization` and `general`. Clear keyword/intent signals select a
specialist label; ambiguous or conflicting signals remain `general`.
Classification is local and does not call a model, access the network, grant
capabilities or change execution permissions. The classifier accepts a
validated explicit task label for future trusted metadata integrations.

### Local semantic embedding adapter

- `OpenAICompatibleEmbeddingProvider` implements the existing
  `EmbeddingProvider` protocol.
- It supports the standard OpenAI-compatible `/embeddings` response shape and
  a direct embedding response shape.
- The endpoint must be loopback-only. Memory text is private and must not be
  sent to an arbitrary remote embedding service by default. The HTTP transport
  bypasses environment proxies and refuses redirects to prevent accidental
  memory egress.
- Model, dimension and timeout are explicit. Responses are checked for exact
  dimensions, numeric finite values and non-zero norm, then normalised.
- The transport is injectable for deterministic tests and alternative local
  runtimes.

The existing `MemoryManager` already accepts an injected embedder, so this
provider can be enabled by configuration without changing storage semantics.
The default remains deterministic hashed n-gram retrieval until an operator
explicitly configures and validates a local embedding model. Embedding storage
names are derived from model identity and vector dimension; changing provider
does not reinterpret old vectors. `MemoryManager.reembed_missing()` adds a
bounded, repeatable batch path to populate the new provider namespace without
blocking startup.

### Resource pressure forecasting

- `orion.hardware.forecast` provides a bounded, pure linear-trend forecast for
  RAM and VRAM headroom.
- Forecasts require timestamped observations and return `unknown` when the
  sample minimum is not met.
- Warnings and critical states distinguish forecast reserve pressure from a
  current reserve breach.
- `HardwareManager.collect_telemetry()` reads Windows RAM usage and each
  NVIDIA GPU's VRAM usage separately through read-only WMI and nvidia-smi
  queries. It records one RAM sample and one sample per GPU, never sums
  independent VRAM pools, and records nothing when RAM measurements are
  unavailable or invalid.
- `HardwareManager.forecast_resource_pressure()` builds forecasts only from
  recorded timestamped telemetry and can forecast RAM or one GPU UUID at a
  time. Invalid timestamps are ignored; no readings are fabricated.
- System Monitor refresh now collects actual usage telemetry, displays VRAM
  per GPU, and surfaces RAM/per-GPU forecast status, sample count, horizon and
  headroom. Insufficient data is shown as unknown.

This is an estimate, not a predictive guarantee. It does not automatically
start/stop inference or kill a task. The live Windows/NVIDIA collection still
requires validation on the target workstation.

## Validation

New unit coverage:
- `tests/unit/test_model_routing.py`
- `tests/unit/test_memory_embeddings_provider.py`
- `tests/unit/test_resource_forecast.py`
- additional tests in `tests/unit/test_hardware.py`
- `tests/unit/test_task_classifier.py` and resident conversation routing tests

GitHub Actions runs are the authoritative clean-Windows validation. Do not mark
this branch green until the latest branch-head run completes successfully.
No local GPU, microphone, trainer, external delegation endpoint or live game
validation is implied by these unit tests.

## Automatic routing control and visibility

- Automatic routing is disabled by default and is an explicit persisted UI preference.
- The Model Manager exposes an enable/disable control. Enabling it activates the deterministic conversation classifier and resource-aware route provider; disabling it keeps the active model for every turn.
- The latest routing decision is shown with the selected profile, the router's reason, and per-profile rejection explanations.
- The setting is restored when the Workstation starts. Remote Core clients do not pretend to control a remote process's local routing preference.

## Remaining application work

1. Define and document routing metadata for every real model profile, using
   benchmarked VRAM, latency and quality values. Never infer these from model
   names; retain unknown values as unknown.
2. Add an explicit UI control for enabling/disabling automatic routing and a
   visible explanation of the last routing decision and rejection reasons.
3. Add provider configuration for the loopback embedding endpoint and model.
   Keep hashed n-gram as the offline default; report which embedder is active.
4. Wire `reembed_missing()` into an explicit background maintenance job when
   the configured embedding provider changes. Do not block startup or alter
   memory provenance.
5. Validate live telemetry collection and conversation routing on the target
   Windows workstation, including multi-GPU UUID matching, stale-data
   behaviour and nvidia-smi failure. Do not let forecasts autonomously kill or
   unload a user task.
6. Complete Qwen 3.5 4B prompt/plan evaluation, including multi-turn grounding,
   malformed tool arguments, cancellation and recovery.
7. Complete specialist delegation through a configured external transport.
   Local in-process delegation is not evidence of external-agent connectivity.
8. Complete the real trainer connector, held-out evaluation, candidate
   promotion and rollback against the actual trainer installation.
9. Finish Windows process isolation beyond Job Object lifetime containment.
   Use a restricted token/AppContainer or another tested low-privilege boundary.
10. Validate live microphone capture on a real input device and the selected
    window/game interaction loop on an actual supported application.
11. Complete end-to-end UI wiring for task status, audit history, model health,
    memory controls, skill permissions and evolution experiments.
12. Add controlled self-improvement experiments with immutable baselines,
    reproducible evaluation, explicit promotion approval and rollback.

## Safety invariants

- The model proposes; deterministic application code validates and authorises.
- Autonomy never grants a missing capability permission.
- No arbitrary remote service receives memory or conversation content.
- Unknown hardware/model measurements are treated as unknown, not as zero.
- No VRAM pooling is assumed between the GTX 1660 and GTX 980.
- Training, model promotion, destructive filesystem changes and external
  delegation remain approval-gated.
- A feature is operational only after its configured integration and runtime
  acceptance checks pass.
