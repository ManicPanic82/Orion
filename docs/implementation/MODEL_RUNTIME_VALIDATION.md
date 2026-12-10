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
