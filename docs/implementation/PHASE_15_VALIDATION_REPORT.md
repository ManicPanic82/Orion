# Phase 15 real validation report (GTX 1660)

Date: 2026-11-29

## Validated hardware
- GPU: NVIDIA GeForce GTX 1660 (6144 MiB)
- Driver: 560.94
- CUDA reported by driver: 12.6
- CPU/RAM: Intel Core i7-6700K, 32 GB (from prior inventory)

## Validated software
- Python: 3.12.10 (global environment; `.venv` remains dependency-light)
- PyTorch: 2.14.0+cu126, CUDA available, device name NVIDIA GeForce GTX 1660
- Ollama: 0.40.19 with OpenAI-compatible endpoint at `http://127.0.0.1:11434/v1`

## Validated Orion path
- `OpenAICompatibleLocalModelHost("ollama")` validates loopback endpoint correctly.
- Endpoint `/v1/models` reports available models.
- Model profile `ollama-tinyllama` (`tinyllama:latest`, backend `ollama`) loaded successfully through `ModelManager.load_profile`.
- `ModelManager.is_ready` became `True`.
- `OrionCore.start()` reached `READY` with a non-mock model host.
- A conversation request completed through `ConversationManager.respond` with streaming deltas.

## Measured observations
- Cold-start inference for `tinyllama:latest` took approximately 47 seconds on the first request after model load; the follow-up benchmark request did not complete within 120 seconds, so warm-request timings were not recorded.
- Orion host timeout was adjusted from 10 seconds to 30 seconds to accommodate model loading while preserving 0.5-second cancellation polling.

## Small-model VRAM benchmark (GTX 1660, 4 GiB target)

Measured peak VRAM during a short completion request with `keep_alive=0`:

| Model | Peak VRAM (MiB) | Fits 4 GiB? | Notes |
|---|---:|---|---|
| tinyllama:latest | 1864 | Yes | Fastest cold load (~2.6 s) |
| qwen3.5:2b | 4240 | No (slightly over) | 44.1 s |
| qwen2.5-coder:3b | 3528 | Yes | 25.4 s |
| qwen3:1.7b | 3422 | Yes | 20.1 s |
| deepseek-r1:1.5b | 2155 | Yes | 21.7 s |
| phi4-mini:latest | 4775 | No | 34.7 s |
| qwen2.5-coder:1.5b-base | 2542 | Yes | 15.3 s |
| gemma3:4b | 4899 | No | 47.3 s |

Baseline desktop VRAM was about 1117-1154 MiB. Models marked "No" exceeded the 4096 MiB target on this workstation.

## Not validated
- GTX 980 Maxwell compatibility (hardware not installed).
- Larger-model VRAM profiles and sustained operation.
- Training connector through Simple HF Trainer or any other trainer.
- Wake-word/VAD voice, delegation transport, or gaming capture.

## Conclusion
Phase 15 now has one measured, successful real inference path on the GTX 1660 using Ollama. This does not imply general model, VRAM, or hardware support beyond the tested configuration.
