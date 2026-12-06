# Delegation runtime validation

Date: 2026-12-06
Environment: Windows 11, CPython 3.12, Ollama on `127.0.0.1:11434`.
Model: `qwen2.5-coder:3b`.
Transport: `LocalDelegationTransport` (in-process) calling the local model host.

## Configuration

`build_default_services` composes delegation when a real model host is
available:

- `LocalDelegationTransport(local_handler, timeout_s=120)` runs each handoff on
  a worker thread with a bounded timeout and a cancel event.
- `RealDelegationProvider(transport=..., gateway=..., verifier=None)` binds
  every handoff to the Core `PermissionGateway`.
- `DelegationManager` owns the task list; `progress()` is the authoritative
  status source (`submit` is non-blocking).

No external endpoint is required: the transport is the local resident model.
An external main-agent transport remains an injection point, not a default.

## Permission behaviour (observed)

A delegation requires a matching grant; `AUTONOMOUS`/`STANDARD` mode alone
returns `REQUIRE_APPROVAL`. The provider authorises each operation with its own
action name, so the grant must match `submit` (or `*`), not just the
capability id:

```python
PermissionGrant(
    capability_id="delegation.external_transfer",
    action="*",
    resource="*",
    scope="*",
)
```

This is deliberate: approval is per operation (`submit`, `cancel`) and cannot
be widened by autonomy mode.

## Live check

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe C:\Users\Richard\AppData\Local\Temp\opencode\orion_delegation_live_check.py
```

Observed on this workstation:

```text
provider=RealDelegationProvider
provider_available=True
provider_health=True
delegation_submit_seconds=0.04
delegation_submit_status=submitted
delegation_status=completed
delegation_polls=2
delegation_seconds=0.54
delegation_error=None
delegation_answer='ORION DELEGATION OK'
handoff_inherited=True
verified_with_checker=True
exit=0
```

What this proves:

- The real provider (not the mock) is composed and available.
- `submit` is non-blocking and returns `submitted`; `progress()` reached
  `completed` in 0.54 s with the exact requested answer.
- The handoff carried `permission_context.inherited=True`; the external agent
  cannot declare its own permissions.
- Result verification ran through the explicit checker and passed.

## Limits

- The transport is the local resident model, not a remote main agent. A remote
  transport still needs a configured endpoint and is out of scope until one is
  provided.
- This validates one successful handoff. Timeout, cancellation and failure
  paths are covered by unit tests (`tests/unit/test_delegation*`), not by this
  live run.
- Returned work is only "verified" through the caller-supplied checker; there
  is no automatic semantic verification.
