# ADR-015: Capability reporting observes; it does not validate

## Status

Accepted 2026-11-27.

## Context

Phase 3/15 require discovery of inference backends and hardware reporting. The
target workstation has a GTX 1660 used for training and an intended GTX 980
(Maxwell) for resident inference. Neither Maxwell compatibility, modern CUDA
package support, training-connector behaviour, benchmarks nor sustained
operation have been measured in this repository. A UI that turns detection
into a support claim would violate the evidence-over-claims principle.

## Decision

- Add `orion.hardware.capability.HardwareCapabilityReporter` and
  `CapabilityReport` (schema 1.0). They combine actual inventory observations
  with a read-only backend signal from `probe_local_backend` using
  `importlib.util.find_spec` only — no module import, benchmark or device
  initialisation.
- A probe result is downgraded unless device discovery was explicitly
  observed. Probe failures produce `device_discovery="failed"` with a reason
  based on the exception type only, never `available=True`.
- Four validation fields are always `unvalidated` until a separate, measured
  validation workflow records results: GTX 980 Maxwell, GTX 1660 training
  connector, inference benchmarks, sustained operation.
- GPU-name predicates (`is_gpu_observed`, `maxwell_candidate_present`) report
  presence only, never compatibility.
- System Monitor shows device discovery, module presence and those four
  validation markers; inventory and telemetry retain their existing meaning.

## Consequences

- Real GPU names and reported VRAM are visible, but no performance, CUDA,
  compatibility or stability claim is made.
- Hardware capability reporting is conditional on observed data and remains
  honest when probes are absent or fail.
- Actual validation, if performed later, must be recorded with exact commands,
  version numbers and measured results in a new document and decision.

## Security/privacy impact

Probe details are bounded and redacted before export; no credentials or raw
prompts are included. No hardware or CUDA environment is modified.

## Migration implications

None. `EnvironmentManifest` is intentionally unchanged to preserve its export
shape.

## References

`src/orion/hardware/capability.py`, `src/orion/hardware/manager.py`,
`src/orion/models/host_real.py`, `src/orion/ui/pages/system_monitor.py`,
ADR-008, AGENTS.md section 11.
