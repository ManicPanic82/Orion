# Phase 15 Handoff — Hardware and Performance Validation

Phase: 15
Status (2026-11-27): **foundation implemented; real validation NOT performed**

## Milestone 3 — Resident AI local inference (2026-11-27)

The model integration part of this phase now supports opt-in Ollama and LM
Studio local OpenAI-compatible endpoints through the existing `ModelManager`
host. Chat history is durable in Core SQLite; embedded and remote Core modes
stream over worker threads. Conversation stop is requested separately from
confirmed completion, and generated text cannot directly invoke capabilities.
Task creation is an explicit UI action through Core's existing objective/task
pipeline and Permission Gateway.

Focused validation on this integration used HTTP fakes and a mock Core. No real
Ollama/LM Studio installation or GPU inference was available/used in this
validation. Hardware support remains unvalidated as recorded below.

## Historical validation (phase branch)

- `.\.venv\Scripts\python.exe -m pytest` → 243 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.
- Hardware benchmark model numbers not claimed; mock telemetry only.

## Current scope (integration pass, 2026-11-27)

This phase now has honest discovery and reporting, **not** hardware validation.

### Implemented

- `HardwareManager.collect_inventory()` performs real PowerShell/WMI queries on
  Windows for CPU, physical RAM, OS caption/version/build and video
  controllers, and prefers `nvidia-smi` rows for NVIDIA VRAM/driver/UUID.
  WMI `AdapterRAM` values at or above the 32-bit saturation boundary are treated
  as unknown rather than reported as real VRAM.
- `orion.hardware.capability` adds a versioned (`1.0`), Qt-free
  `CapabilityReport`. Module presence is checked with `find_spec` only; no
  inference library is imported. A backend probe is downgraded unless device
  discovery was explicitly observed; failures report `device_discovery="failed"`
  with an exception-type reason and never `available=True`.
- Four validation fields are always `unvalidated`: GTX 980 Maxwell, GTX 1660
  training connector, inference benchmarks, sustained operation. GPU-name
  predicates report presence only, never compatibility.
- System Monitor displays the real inventory, recorded telemetry and a
  "Capability validation" card containing the four explicit `unvalidated`
  markers and the probe reason. `EnvironmentManifest` is intentionally
  unchanged to preserve its export shape.
- `orion.models.host_real.RealLocalModelHost` remains fail-closed until an
  availability-checked probe and injected backend callables are supplied. The
  model host adapters now import Core health types at call time, removing the
  `models → core → services → models` import cycle.

### Files

- `src/orion/hardware/capability.py` (new), `src/orion/hardware/manager.py`.
- `src/orion/models/host.py`, `src/orion/models/host_real.py` (import-cycle fix).
- `src/orion/ui/viewmodels/system_monitor_vm.py`,
  `src/orion/ui/pages/system_monitor.py` (capability card).
- Tests: `tests/unit/test_hardware_capability.py`,
  `tests/unit/test_system_monitor_capability.py`,
  `tests/qt/test_system_monitor_capability_page.py`.

### Verification (exact commands and observed results)

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_hardware_capability.py tests/unit/test_hardware.py tests/unit/test_model_host.py
# 27 passed (hardware stream), later extended by System Monitor capability tests

.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_system_monitor_capability.py tests/qt/test_system_monitor_capability_page.py tests/unit/test_ui_viewmodels.py tests/qt/test_new_pages.py
# 23 passed

.\.venv\Scripts\python.exe -m pytest -q
# 619 passed

.\.venv\Scripts\python.exe -m ruff check .
# All checks passed

.\.venv\Scripts\python.exe scripts\smoke_launch.py --page system_monitor --output artifacts\integration-system-monitor-live.png
# exit 0; real Windows window; screenshot shows GTX 1660 inventory and four "unvalidated" markers
```

Live inventory on this workstation observed an NVIDIA GeForce GTX 1660 with a
reported 6144 MiB and an Intel i7-6700K; the GTX 980 was **not** observed and no
Maxwell compatibility conclusion was drawn.

### Explicitly not validated / blocked on user or hardware

- No inference benchmark, tokens/s, latency, VRAM profile or OOM measurement.
- No GTX 980 installation or Maxwell compute-capability 5.2 package test.
- No `torch`/`bitsandbytes`/`Unsloth` CUDA compatibility verification.
- No GTX 1660 training connector run through the real trainer.
- No sustained-operation, thermal or recovery soak test.
- No Python/CUDA environment was changed and no dependency was installed, so
  the known-working GTX 1660 training environment is untouched.

### Decisions required from the user

Validation requires explicit user authorisation for hardware experiments and a
documented test plan (model/revision, backend version, CUDA toolkit, batch
sizes, duration, acceptance thresholds). See ADR-015 and the hardware checklist.
