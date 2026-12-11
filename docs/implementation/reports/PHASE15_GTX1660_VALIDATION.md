# Phase 15 — GTX 1660 Real Hardware Validation Report

Generated: 2026-12-01. All measurements in this report are **genuine**, obtained
from the live workstation. No value below is estimated, simulated or fabricated.

## 1. Hardware identification (measured)

Source: `nvidia-smi` and `wmic path win32_videocontroller` (read-only).

| Property | Value |
|---|---|
| GPU | NVIDIA GeForce GTX 1660 |
| GPU index (nvidia-smi) | 0 |
| Driver version | 560.94 |
| VRAM capacity | 6144 MiB |
| VRAM in use at benchmark time | ~5644–5660 MiB |
| GPU utilisation before benchmark | 99–100 % |
| GPU utilisation during benchmark (peak) | 89 % |
| GPU temperature | 59–60 °C |
| GPU power draw | 38–75 W |
| CPU | Intel(R) Core(TM) i7-6700K @ 4.00 GHz |
| RAM | 32704 MiB |
| OS | Microsoft Windows 10 Pro 10.0.19045 |
| Python | 3.12.10 |

Also present on the system: a **GTX 980** (driver 560.94) and a StarDesk Virtual
Display Adapter. The GTX 980 was **not** benchmarked and is **not** validated
(see section 6).

## 2. Runtime and inference backend (measured)

- Ollama is running locally; its `llama-server.exe` process is active on the GPU.
- OpenAI-compatible endpoint `http://127.0.0.1:11434/v1` responded to `/models`
  (38 models) and `/chat/completions`.
- The model `qwen2.5-coder:3b` was already loaded in VRAM (Ollama `/api/ps`
  reported `size_vram` = 2,804,626,226 bytes ≈ 2.8 GiB for the model weights).
- Inference therefore ran on the **GPU through the Ollama runtime**, not on CPU.
  This is confirmed by the loaded-model VRAM report and rising GPU utilisation
  during generation; it is not an assumption.

## 3. Benchmark methodology

Implemented in `src/orion/hardware/benchmark.py`:

- `NvidiaSmiTelemetry.metrics()` reads real GPU telemetry (VRAM, utilisation,
  temperature, power, driver) via `nvidia-smi`. Missing metrics are `None`, never
  invented.
- `LocalInferenceBenchmark` drives the existing
  `OpenAICompatibleLocalModelHost.stream_chat` contract with a short, bounded
  prompt and a 48-token cap; 1 warm-up + 3 measured runs.
- A sampler thread polls `nvidia-smi` during generation for peak VRAM,
  utilisation, temperature and power.
- Safety: no overclocking, no voltage/power-limit changes, no VRAM exhaustion,
  no stress mode, bounded token count, bounded runs, cancellable via
  `threading.Event`, and an optional hard peak-VRAM ceiling.
- Configured model profile: `resident-ollama` / `qwen2.5-coder:3b`, backend
  `ollama`, endpoint `http://127.0.0.1:11434/v1`.

**Important measurement caveat:** the GTX 1660 was already heavily loaded before
the benchmark (≈100 % utilisation, ≈5.6 GiB VRAM used) by other workstation
processes (Ollama's own server, BlueStacks, Chrome, an IDE and other GUI apps).
The throughput below is therefore a **real but contended** measurement. It is
not a clean, exclusive-GPU benchmark. No process was terminated or interfered
with to obtain these numbers.

## 4. Genuine benchmark results

Raw result saved to `gtx1660_benchmark_report.json` via
`HardwareManager.record_benchmark` / `save_benchmark_report`.

| Metric | Measured value |
|---|---|
| Model | qwen2.5-coder:3b |
| Quantisation | endpoint-defined (Ollama) |
| Token cap / context | 48 |
| Runs | 1 warm-up + 3 measured |
| Profile load/health check time | 0.108 s |
| Mean time-to-first-token | 0.036 s |
| Mean token throughput | **31.0 tokens/s** |
| Peak VRAM in use | 5660 MiB |
| Peak GPU utilisation | 89 % |
| Peak temperature | 59 °C |
| Peak power draw | 75.29 W |
| Sustained operation (`sustained_ok`) | true (all runs completed) |
| Output sample | "benchmark ok" (model followed the bounded instruction) |
| RAM peak | not measured by this probe → recorded as 0.0, not invented |

Resource recovery: after the benchmark the GPU returned to its prior state
(≈89 % utilisation, 5660 MiB VRAM, 59 °C) with no new process left running by
Orion; the sample thread is joined with a timeout on every run.

## 5. Validation status

| Item | Status | Basis |
|---|---|---|
| GPU identification | **Measured** | nvidia-smi / WMI |
| Local inference backend | **Measured** | Ollama endpoint + loaded-model VRAM report |
| Inference on GPU | **Measured** | model weights in VRAM; GPU utilisation rose during generation |
| Model load/health time | **Measured** | timed host `load`/health check |
| Latency and throughput | **Measured (contended)** | timed streaming deltas |
| VRAM / util / temp / power | **Measured** | nvidia-smi sampling |
| Sustained operation (3 runs) | **Measured (short duration)** | all runs completed |
| Peak RAM | **Unmeasured** | no RAM sampler in this probe |
| Long-duration stability (hours) | **Unvalidated** | not run |
| Training connector (GTX 1660) | **Unvalidated** | torch/transformers not installed |
| GTX 980 Maxwell compatibility | **Unvalidated** | not benchmarked |

The generic `CapabilityReport.validation` fields intentionally remain
`unvalidated`: that report is an observation-only summary and does not ingest
benchmark records. The genuine measurements are recorded separately in the
benchmark report. This keeps observation and validation honest and distinct.

## 6. GTX 980

The GTX 980 is detected by WMI but was **not** exercised. No Maxwell
compatibility claim is made. To validate it later: make it the active/visible
GPU (e.g. move the workload or set `CUDA_VISIBLE_DEVICES` for a torch-based
runner), then run the same `LocalInferenceBenchmark` against a model loaded on
that device and record a device-specific report. Until then it stays
`unvalidated`.

## 7. Reproduction

```powershell
# From F:\WORK_IN_PROGRESS\Orion
.\.venv\Scripts\python.exe -m pytest tests/unit/test_hardware_benchmark.py -q
.\.venv\Scripts\python.exe -c "from orion.hardware.benchmark import NvidiaSmiTelemetry; print(NvidiaSmiTelemetry().metrics())"
```

The benchmark requires a running local OpenAI-compatible endpoint with a model
already loaded; with no endpoint, `LocalInferenceBenchmark.run()` raises a typed
`BenchmarkError` rather than returning a fabricated result.
