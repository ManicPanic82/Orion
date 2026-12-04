# Automation runtime scope

Date: 2026-12-04
Environment: Windows, CPython 3.12, Orion Core composition root.

## Policy model

Automation is **default-deny**. Two independent layers must both allow a
command:

1. The provider document (`%APPDATA%\Orion\providers.json` → `automation`)
   supplies approved roots and an executable allowlist. Empty scope means no
   automation service is constructed at all.
2. Every execution still passes through the Permission Gateway. Autonomy level
   never grants a permission that is not configured; without a grant the
   request raises `PermissionError` and is audited as `denied`.

Hard constraints enforced before wiring (`orion.config.providers`):

- Roots must be existing absolute directories.
- Each approved executable must be an existing absolute file **inside** one of
  the approved roots.
- Shell executables (`cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`) and
  script launchers (`.bat`, `.cmd`, `.ps1`, `.vbs`, `.js`, `.wsf`) are rejected.
- Working directories are resolved and must stay inside an approved root.

## Configured scope on this workstation

The scope is intentionally a harmless smoke-test sandbox, not a production
allowlist:

```json
"automation": {
  "approved_roots": [
    "C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion-automation"
  ],
  "allowed_executables": [
    "C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion-automation\\where.exe"
  ]
}
```

`where.exe` is a copy of the Windows System32 utility so that it is a real
executable inside the approved root. It has no side effects (it only queries
search paths). Replace this scope with the directories and tools you actually
want Orion to run.

To change it, edit `providers.json` (or call
`ProviderConfigurationStore.save`), keeping the default-deny rules above. The
Automation page then shows the granted roots and allowlist; it is read-only.

## Live validation

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe C:\Users\Richard\AppData\Local\Temp\opencode\orion_automation_check.py
```

Observed:

```text
automation_configured=True
approved_roots=['C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion-automation']
allowed_executables=['C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion-automation\\where.exe']
model_host_preserved=ollama:qwen2.5-coder:3b
allowed_exit_code=0
allowed_output_first_line='C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion-automatio'
allowed_timed_out=False
audit_outcome=completed
denied_without_grant=True
denied_audit_outcome=denied
core_automation_wired=True
core_automation_roots=['C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion-automation']
```

What this proves:

- The real provider configuration round-trips through
  `ProviderConfigurationStore` with the existing Ollama model host preserved.
- A real process runs (`where.exe` printed the sandbox path) and the audit
  record reports `completed`.
- Denying the gateway grant blocks the same command before it starts and audits
  `denied`.
- `build_default_services` picks the document up and constructs the automation
  service with the same roots.

## Notes and limits

- The sandbox lives under the OS temp directory. If a cleanup tool removes it,
  the allowlisted executable no longer resolves; automation then fails closed
  until the executable is restored or the scope is re-pointed at a stable
  directory.
- No OS-level isolation (job objects, restricted token or AppContainer) is
  applied yet; isolation remains a separate production-hardening task.
- Execution output is never copied into the audit record; the request snapshot
  excludes environment values.
- Tests: `pytest tests/unit/test_automation.py tests/unit/test_automation_wiring.py tests/unit/test_automation_capability.py -q`.
