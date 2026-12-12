# Model Benchmark Evidence

Orion routing metadata must be derived from a real, completed benchmark. A
profile name, model file size, GPU memory capacity, or guessed throughput is not
benchmark evidence.

## Artifact format

The orion.models.benchmark.ModelBenchmark class is the versioned JSON record.
Create records only after the backend has actually loaded the exact model and
completed the measured workload. The record captures:

- Immutable model identity, revision and SHA-256; adapter identity/revision
  when applicable.
- Backend and version, quantisation, tested context, device kind and measured
  workload sample count.
- GPU UUID, model, total VRAM, driver and CUDA version for GPU/hybrid runs.
- Load time, first-token latency, prompt throughput, generation throughput,
  peak VRAM and peak system RAM.
- Held-out quality score and the exact evaluation dataset identifier.
- Timestamp with timezone, environment manifest and failure notes.

GPU records require a device UUID and observed peak VRAM. CPU records must not
claim GPU identity or VRAM. Never add memory from separate GPUs together.
Incomplete, invalid, stale, future-dated or identity-mismatched records cannot
produce routing metadata.

## Routing eligibility

Use apply_benchmark_to_profile(profile, benchmark) only after loading the
record. It checks model identity/revision, the exact model SHA-256 stored in
profile metadata, backend, quantisation, context coverage and adapter
identity/revision. Records older than 30 days are rejected by default; callers
may set a stricter freshness window. The runtime routing provider independently
rejects missing, malformed, stale or future-dated benchmark evidence. The
profile is only updated after all checks pass.

The generated metadata.routing object contains the measured task support,
first-token latency, held-out quality, generation/prompt throughput, benchmark
identity and device identity. GPU VRAM estimate is the observed peak plus a
15% headroom margin, rounded up. This is still a conservative estimate, not a
guarantee. The runtime router must also have fresh live telemetry for that exact
GPU UUID and retains its own live reserve. It cannot transfer a GTX 1660 budget
to a GTX 980 or vice versa.

quality_score must come from a repeatable held-out evaluation on the named
dataset, normalized to 0..1. Do not enter a subjective guess. supported_tasks
must reflect tasks actually evaluated for the profile; keep it at general
until specialist task coverage has been demonstrated.

## Example: attach an existing result

~~~python
from orion.models.benchmark import ModelBenchmark, apply_benchmark_to_profile
from orion.models.profile import ModelProfile

profile = ModelProfile.from_json(open("profile.json", encoding="utf-8").read())
benchmark = ModelBenchmark.load("benchmark-gtx980.json")

# The profile must already contain an independently computed artifact SHA-256.
if profile.metadata.get("model_sha256") != benchmark.model_sha256:
    raise ValueError("Profile artifact hash does not match benchmark")
apply_benchmark_to_profile(profile, benchmark)
with open("profile.json", "w", encoding="utf-8") as output:
    output.write(profile.to_json())
~~~

This code validates and attaches an already measured artifact. It does not run
inference or manufacture metrics. The benchmark collection process must record
actual backend counters and OS/GPU telemetry; CI unit tests validate the schema
and policy only, not hardware performance.

## Target workstation

Run and store independent records for each device/backend/quantisation/context
combination. In particular, the GTX 1660 6 GB and GTX 980 4 GB are separate
measurement targets. Include the exact GPU UUID in each record. Never pool
their VRAM, and do not promote a profile to automatic routing until its
benchmark and the live runtime support have both been verified.
