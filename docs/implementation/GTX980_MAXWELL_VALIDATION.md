# GTX 980 (Maxwell 5.2) validation

Date: 2026-12-06 (continued 2026-12-10)
Environment: Windows 10 Pro 19045, Core i7-6700K, 32 GB RAM, NVIDIA driver 560.94,
CUDA 12.6 runtime, CPython 3.12.

The ASUS GTX 980 4 GB is installed alongside the GTX 1660 6 GB.
`nvidia-smi` and Orion's hardware inventory both see it:

```text
0  NVIDIA GeForce GTX 1660   6144 MiB  0000:01:00.0  (display)
1  NVIDIA GeForce GTX 980    4096 MiB  0000:02:00.0  (no display)
driver 560.94, CUDA 12.6
```

`HardwareManager().capability_report().maxwell_candidate_present()` returns
`True`. Two GPUs do **not** pool memory; every measurement below is per device.

## Resident model on the GTX 980 (works)

`qwen2.5-coder:3b` (Q4_K_M) through llama.cpp's CUDA backend, pinned with
`--device CUDA1`, context 8192, f16 KV cache. Script:
`C:\Users\Richard\AppData\Local\Temp\opencode\orion_gpu_llama_bench.py`.

```text
load_seconds=2.57
baseline_mem_mb=385  peak_mem_mb=2770  after_stop_mem_mb=385
tokens_per_s_median=39.59  min=39.47  max=39.87
ttft_s_median=0.225
max_temp_c=76.0  max_power_w=195.61
```

Sustained run, 60 completions (207 s of generation):

```text
tokens_per_s_median=39.48  min=39.30  max=39.71
first_half_median=39.52  second_half_median=39.47  drift=-0.11%
max_temp_c=78.0  max_power_w=198.46
after_stop_mem_mb=385
```

- The model + KV cache fit in 4 GB: about 2.4 GB, with 385 MB already used by
  another local llama.cpp server.
- Throughput is flat over 207 s (no thermal or power throttling), the card
  reaches its 195 W limit, and peaks at 78 °C.
- Unloading releases all VRAM; the next run loads again in 2.6 s.

GTX 1660 comparison, identical configuration:

```text
tokens_per_s_median=60.57  ttft_s_median=0.062  max_temp_c=72  max_power_w=89.67
```

The 980 is about 65% of the 1660's generation throughput on this model, at more
than twice the power draw. Both are usable; the 1660 is the faster card.

## Orion end to end on the GTX 980

`C:\Users\Richard\AppData\Local\Temp\opencode\orion_gtx980_live_check.py`
starts llama-server on `CUDA1` only and points Orion's real
`OpenAICompatibleLocalModelHost` at it (`resident-lm_studio` profile):

```text
core_state=ready
model_ready=True model_mock=False
active_profile=qwen2.5-coder-3b
matrix_model=REAL | Loaded profile resident-lm_studio.
matrix_planner=REAL | ModelPlanner using the model host.
chat_status=complete chat_seconds=0.60
chat_content='ORION GTX980 OK'
plan_seconds=3.80 plan_steps=1
plan_step=echo input={'text': 'GTX 980 planning works'}
```

So Core chat and model-driven planning both run on the 980 with a real,
non-mock profile.

## Ollama on the GTX 980 (not usable for pinning)

Ollama 0.40.21 detects the card correctly:

```text
inference compute id=1 library=CUDA compute=5.2 name=CUDA1
  description="NVIDIA GeForce GTX 980" driver=12.6 total="4.0 GiB"
```

but it has no per-GPU selection. `CUDA_VISIBLE_DEVICES=1` on the server is
overridden by Ollama's own scheduler, which chose the GTX 1660 (most free
memory) - confirmed by VRAM moving on the 1660 and not the 980.
`OLLAMA_SCHED_SPREAD=1` allocates on both GPUs (the 980 received ~890 MB for
the 3B model and ~310 MB for tinyllama) but the model load never completed:
two attempts timed out after 180-300 s, including a 637 MB model, while
single-GPU loads finish in about 4 s. Do not rely on spread across the
Maxwell/Turing pair.

Ollama single-GPU on the 1660, for reference: 62.5 tok/s median for
`qwen2.5-coder:3b` at 100% GPU (16384 context).

## STT on the GTX 980 (fails)

`faster-whisper` `tiny.en` on the same SAPI WAV, via Orion's audio decoding:

| Device | Compute type | Load | Median transcribe | Result |
| --- | --- | --- | --- | --- |
| CPU | int8 | 0.92 s | 0.36 s | ok |
| GTX 1660 | float16 | 0.87 s | 0.16 s | ok |
| GTX 1660 | float32 (control) | 0.94 s | 0.10 s | ok |
| GTX 980 | float32 | - | - | fails |

CTranslate2 4.9.2 reports `get_supported_compute_types('cuda', 1) == {'float32'}`
for the 980 (the 1660 supports float16, float32, int8, int8_float16,
int8_float32), but the first inference fails:

```text
RuntimeError: parallel_for failed: cudaErrorInvalidDevice: invalid device ordinal
```

The identical float32 configuration succeeds on the 1660, so the failure is
specific to Maxwell 5.2: this CTranslate2 build has no executable CUDA kernels
for it. STT must stay on CPU (current default) or the GTX 1660.

## Constraints recorded

- No VRAM pooling: a model must fit on one device, or be layer-split with an
  explicit `--tensor-split` as the other running server does.
- Maxwell support is backend-specific and must never be assumed: ggml CUDA
  works, CTranslate2 CUDA does not.
- Ollama cannot target the 980; the validated resident path on that card is a
  direct llama.cpp server. Orion can use it through the OpenAI-compatible host.
- PSU, connector, clearance and cooling requirements in
  `HARDWARE_CHECKLIST.md` are physical checks for the user; this document only
  records runtime behaviour under load (195 W sustained, 78 °C peak).
- The GTX 1660 training environment was not re-validated with a real trainer -
  the user has not provided a trainer endpoint/command yet. The 1660 remains
  visible and works for inference and STT as shown above.
