# Real runtime validation (2026-12-03)

## Configuration
- `providers.json`: `provider_mode=external`, Ollama backend, loopback endpoint
  `http://127.0.0.1:11434/v1`, model `qwen2.5-coder:3b`.
- Core composes `OpenAICompatibleLocalModelHost` and `ModelPlanner`.
- Resident profile `resident-ollama` loads successfully; `ModelManager.is_ready=True`.

## Observed result
```
provider_mode external
model ollama qwen2.5-coder:3b
host OpenAICompatibleLocalModelHost mock False
planner ModelPlanner model_driven True
core ready model_ready True
health model ['local model endpoint ready']
chat status complete
chat response 'ORION_READY'
planned [('echo', {'message': 'hello'})]
```

- Chat used the real Ollama model and returned the requested token sequence.
- Model-driven planning returned a valid registered `echo` step.
- The planner parser was hardened to accept common markdown JSON fences and
  synonym idempotency labels; the registry remains authoritative for the
  persisted classification.
- Socket polling was removed from non-cancellable streams, preventing spurious
  `cannot read from timed out object` failures during planner generation.
- Cold model load required up to 120 seconds; the host timeout was raised to
  accommodate this while retaining bounded requests.

## Not validated
- GTX 980 (hardware not yet installed).
- Real trainer connector.
- Sustained operation under load.
