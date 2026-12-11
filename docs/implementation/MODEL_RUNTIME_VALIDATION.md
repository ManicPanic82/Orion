# Resident model, chat and planning validation

Date: 2026-12-05
Environment: Windows, Windows 11, CPython 3.12, Ollama on `127.0.0.1:11434`.
Model: `qwen2.5-coder:3b` (Q4_K_M, 1.93 GB, 32768 context).
GPU in use for this check: GTX 1660 (GTX 980 is not installed).

## Configuration

`%APPDATA%\Orion\providers.json`:

```json
"provider_mode": "external",
"model_host": {
  "label": "Ollama",
  "backend": "ollama",
  "endpoint": "http://127.0.0.1:11434/v1",
  "model": "qwen2.5-coder:3b"
}
```

`build_default_services` composes `OpenAICompatibleLocalModelHost` and a
`resident-ollama` profile from that validated descriptor. `OrionCore.start()`
loads the profile; no mock host is involved.

## Live check

```powershell
Start-Process ollama -ArgumentList serve -WindowStyle Hidden   # if not running
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe C:\Users\Richard\AppData\Local\Temp\opencode\orion_model_live_check.py
```

Observed on this workstation:

```text
core_state=ready
model_ready=True
model_mock=False
host=OpenAICompatibleLocalModelHost
active_profile=qwen2.5-coder:3b
host_health=ok
matrix_model=REAL | Loaded profile resident-ollama.
matrix_planner=REAL | ModelPlanner using the model host.
chat_status=complete
chat_seconds=0.15
chat_deltas=5
chat_content='ORION CHAT OK'
planner=ModelPlanner
planner_model_driven=True
capabilities=['echo', 'sum', 'fail', 'slow', 'write_file', 'automation.execute']
plan_seconds=2.58
plan_steps=1
plan_step=echo input={'text': 'Orion model planning works'}
task_state=awaiting_approval
task_steps=1
```

What this proves:

- Core starts `ready` with a real non-mock model and the configured profile is
  the active one; the capability matrix reports `REAL`, not `MOCK`/`UNAVAILABLE`.
- Resident chat streams through the real host (5 deltas) and returns the exact
  requested text.
- The agent's planner is `ModelPlanner` (`is_model_driven=True`). It produced a
  valid, bounded plan for a registered capability with the extracted argument.
- The plan persisted through the durable task pipeline and the task stopped at
  `awaiting_approval`: the model proposes, the application still authorises.

## Limits of this validation

- Only plan generation was validated end to end. Executing an approved task
  still requires an explicit approval step and was not run here.
- One prompt and one plan are not a statistical benchmark; latency includes
  Ollama's model load on first use. Repeating the check reuses the loaded model.
- Cancellation, timeout and mid-generation failure handling are covered by unit
  tests, not by this live run.
- The GTX 980 Maxwell profile is now validated separately:
  `docs/implementation/GTX980_MAXWELL_VALIDATION.md` (ggml CUDA works,
  CTranslate2 CUDA does not, Ollama cannot target the card). See also
  `docs/operations/HARDWARE_CHECKLIST.md`.

## Model switching (2026-12-10)

Switching the resident model through the Model Manager exposed two real bugs:

1. `OpenAICompatibleLocalModelHost.stream_chat` capped every request at
   `min(timeout_s, 120)` seconds. Ollama cold-loads a model into VRAM before
   the first token, so loading `qwen2.5-coder:7b` or `deepseek-r1:8b` failed
   with `ModelLoadError: health-check inference failed ... TimeoutError` after
   ~120 s, while `qwen3-vl:4b` succeeded at 108 s. The cap is removed and the
   default request timeout is 600 s (bounded; it is an idle-socket timeout,
   not a total deadline).
2. The Model Manager page ran load/unload synchronously on the GUI thread,
   freezing the window for the whole cold load. Those operations (and server
   start/stop) now run on a worker with a busy state.

HTTP errors now surface the server's own message (for example Ollama's
`timed out waiting for llama-server to start`) instead of only a status code.
Note that Ollama can still fail a load on its own - that is reported, not
hidden. Small models (3B, 4B once warm) switch in seconds.

## Failure classification and recovery (2026-12-11)

The OpenAI-compatible local host now distinguishes failures instead of
reporting them all as one opaque error, and the UI cannot show a ready state
the runtime has not confirmed:

- Out-of-memory runtime messages - in HTTP error bodies and in in-stream error
  events - raise `ModelOutOfMemoryError` with an actionable message (reduce
  context or `max_tokens`, unload other models, or use a smaller quantisation).
  A CUDA OOM is never retried automatically.
- In-stream `{"error": ...}` events are raised instead of being silently
  dropped. Previously an error event produced an empty, apparently successful
  reply.
- A stream that ends without `[DONE]` or a `finish_reason` raises a disconnect
  error and marks the connection `disconnected`; a cancelled stream is not
  reported as truncated.
- `is_busy` exposes an in-flight generation. `check_connection()` probes the
  endpoint and model list, and `recover()` re-establishes a loaded profile only
  when the endpoint answers and still lists the model.
- `ModelManager.display_state` reports `ready`, `busy`, `loading`,
  `recovering`, `unavailable`, `failed` or `unloaded`, and Core's snapshot
  publishes it so the Workstation renders `Model busy`, `Model endpoint
  unavailable` and `Model inference failed` instead of a generic or fake ready
  state.

These paths are covered by deterministic unit tests against a local HTTP test
server (`tests/unit/test_local_model_host.py`, `tests/unit/test_model_manager.py`),
not by a live GPU failure. Forcing a real VRAM OOM and a real server restart on
the GTX 980/1660 remain hardware validation steps.
