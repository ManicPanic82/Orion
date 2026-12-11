# Configuration Policy

## 1. Principles

Configuration is user-owned, validated, versioned, and separate from source code. Defaults must be safe. Environment-specific values must not be hard-coded.

## 2. Configuration categories

- Application/UI preferences.
- Core service settings.
- API binding/session settings.
- Data and model roots.
- Model runtime/profile defaults.
- Autonomy and permission policy.
- Capture/privacy settings.
- Voice providers and devices.
- Project registrations.
- External integration endpoints and credential references.
- Logging and diagnostics.

## 3. Precedence

Define and document a deterministic precedence order when implemented. Recommended order:
1. Compiled safe defaults.
2. Application configuration file.
3. User settings database.
4. Explicit per-run overrides for non-security-sensitive values.

Security-sensitive permissions must not be widened by environment variables or model-generated configuration. Credentials are stored in OS-protected credential storage, not plain config files.

## 4. Validation

- Validate schema and types at startup.
- Reject unknown security-sensitive keys.
- Validate paths and endpoint schemes.
- Validate numeric ranges and resource budgets.
- Report invalid settings with actionable messages.
- Do not silently replace invalid permission settings with permissive defaults.

## 5. Secrets

Store only credential references in ordinary configuration. Use Windows Credential Manager/DPAPI-backed storage or another reviewed secure mechanism. Never commit local config containing secrets.

## 6. Portability

Use configurable data roots and relative references where practical. Do not embed the developer's username, drive letter, home path, GPU index, or local model path in tracked files.

## 7. Migration

Version user configuration. Migrations must preserve user values, create a backup before risky changes, and report any values that cannot be migrated safely.

## 8. Implemented configuration surfaces (2026-11-27)

All files live in the resolved application data directory (override with
`ORION_DATA_DIR`). Their absence is always a safe default.

| File | Purpose | Default | Owner / validation |
|---|---|---|---|
| `settings.json` | UI preferences, active page, Core connection hints | schema 1; embedded Core; MOCK badges visible | `orion.config.store.SettingsStore`; atomic write, quarantine on corruption, refuse newer schema |
| `providers.json` | Provider descriptors, automation scope, filesystem workspace roots and managed llama.cpp server | schema 4; `MOCK`; no extra roots/allowlist | `orion.config.providers.ProviderConfigurationStore`; strict keys, loopback model endpoints, absolute paths, shell rejection, atomic write |
| `core.token` | Core loopback bearer token | created on first standalone Core start | `orion.core.tokens`; DPAPI on Windows with explicit plaintext fallback; mode/reason stored in file; legacy plaintext readable |
| `core.port` | Bound loopback port for remote Workstation | created by standalone Core | `orion.core.__main__`; removed on clean shutdown |
| `core.lock` | Exclusive single-Core marker | created by standalone Core | `CoreInstanceLock`; a second Core exits before touching handshake files |
| `events.db` | Append-oriented event notification archive | standalone Core only | `orion.core.event_archive.EventArchive`; WAL, namespaced migrations, redacted payloads |
| `orion.db` | Authoritative tasks, memories, experiences, permissions, learning, workflows | created by Core composition | versioned SQLite migrations in each subsystem; `workflows.store` restores reviewed state and spent budgets |

### 8.1 Provider selection is not provider activation

`providers.json` records **descriptors only** — labels, backend names, absolute
paths, loopback model endpoints, model identifiers and optional credential
environment-variable names. It cannot carry a callable, a transport, a token
or a credential. Actual implementations are injected programmatically through
`build_default_services(...)`; Ollama and LM Studio local model hosts are the
only built-in exception. Other provider implementations require injection.
Selecting `provider_mode="external"` without the matching injection raises
`ProviderConfigurationError`; no mock is substituted and no provider is
reported as connected. See ADR-012.

### 8.2 Resident AI local model

Resident AI defaults to the labelled mock. See the [local model setup](#resident-ai-local-model-setup)
below for opt-in Ollama and LM Studio configuration. The endpoint is restricted
to loopback HTTP so private conversation prompts do not silently leave the
machine. Keys are read from environment variables and never written to config.

Resident AI can also use the registered web capabilities when the user asks for
them explicitly (for example "search the web for …" or a URL to fetch). The chat
never browses on its own: it first asks for a yes/no confirmation (or an inline
Allow/Deny control), and only then runs `web.search`/`web.fetch` through the
same `CapabilityExecutor` and `Permission Gateway` as the task pipeline (scope
`web.read`). Fetched content is labelled as untrusted external data in the
prompt, bounded to 256 KiB per response, and private/loopback targets are
refused (including redirect targets). Each redirect hop is resolved once and
the connection is pinned to the validated address, so a second DNS answer
cannot pivot to a private target; searches are cached per process and retried
with bounded backoff on transient failures.

Read-only local tasks can also run from chat after the same Allow/Deny
confirmation (currently `fs.list_directory` and `desktop.system_info`); their
bounded results are added to the prompt as labelled local task data. Writes,
process execution and notifications stay in the approval-driven task pipeline.

Optional domain policy in `providers.json`:

```json
"web": {
  "allowed_domains": ["docs.python.org", "python.org"],
  "denied_domains": ["ads.example"]
}
```

Entries are bare lowercase domains and match the host or any subdomain.
`denied_domains` always wins. A non-empty `allowed_domains` restricts page
fetches (including redirect hops) and filters search results; empty lists leave
the SSRF guard as the only restriction.

### 8.3 Automation scope

`providers.json` → `automation.approved_roots` and
`automation.allowed_executables` must be existing absolute paths; executables
must live inside a root, and unrestricted shells (`cmd`, `powershell`, `pwsh`,
`sh`, `bash`, …) are rejected. With no entries, `automation_service` is `None`
and no command can run. These checks precede, but never replace, per-action
`PermissionGateway` decisions.

### 8.4 Workspace filesystem capabilities

Filesystem capabilities are limited to the dedicated `<data-dir>/workspace`
directory when `filesystem.allowed_roots` is absent or empty. Core creates
this directory if needed. Read operations list one directory, inspect metadata,
read a supported text file, and search supported text files. Reviewed write
operations create a supported text file without overwriting, replace an existing
text file after an exact content preview and digest check, and create one
directory beneath an existing parent. No operation renames, deletes, executes
or recursively creates files.

All writes require both a reviewed plan and a short-lived exact `files.write`
Permission Gateway approval. New text content is limited to 64 KiB of UTF-8
bytes; supported text files are allowlisted, binary/NUL content is rejected,
and modification inputs are size-bounded. The review plan binds the target
digest observed during preview; execution refuses a target whose bytes changed
after review. Successful replacement retains the previous content in a sibling
`.orion-recovery-*.txt` file and returns its workspace-relative path in the task
result.

To add access elsewhere, edit `providers.json` and add existing absolute
directory paths under the `filesystem` object:

```json
{
  "filesystem": {
    "allowed_roots": [
      "D:\\OrionProjects"
    ]
  }
}
```

Only the listed directories become roots. Invalid or missing configured roots
make Core startup fail safely; Orion does not create or widen additional roots.
Paths outside those roots, parent traversal, symlinks and junctions are rejected.
Reads, search and writes are bounded; sensitive-name patterns and common
credential formats are excluded or redacted. Permission Gateway approvals
remain required for each reviewed task step. Task results contain requested
bounded text or structured write outcomes; learning experience records keep
only redacted results and hashes of relevant inputs.

### 8.5 Token storage honesty

`save_token()` returns the actual mode (`dpapi` or `plaintext`) and writes the
reason into the file. Windows DPAPI is user-scoped; same-user processes can
read it, elevated or other-user processes are a documented residual risk.
No token value is logged or included in an error. See ADR-013.

### 8.6 Event history

The in-memory `/events` buffer remains bounded and reports gaps; `events.db`
is a durable notification/export archive, **not** a second source of truth.
A reconnecting client reloads `/snapshot`. See ADR-014.

### 8.7 Precedence in practice

Compiled safe defaults → validated `providers.json`/`settings.json` →
explicit per-process keyword injections. Security-sensitive values cannot be
widened by environment variables or by model-generated configuration.
`ORION_DATA_DIR` only relocates the files; it does not authorise a provider.
# Resident AI local model setup

Resident AI defaults to the clearly labelled mock unless a local model host is
explicitly configured. It reuses Orion's model host and accepts Ollama, LM
Studio or llama.cpp through their OpenAI-compatible local API.

Edit `%APPDATA%\Orion\providers.json` (or the path returned by Orion's
`app_data_dir()`) with a descriptor such as:

```json
{
  "schema_version": 4,
  "provider_mode": "external",
  "model_host": {
    "label": "Ollama",
    "backend": "ollama",
    "path": "",
    "endpoint": "http://127.0.0.1:11434/v1",
    "model": "your-model-id",
    "api_key_env": ""
  }
}
```

For LM Studio, set `backend` to `lm_studio` and use
`http://127.0.0.1:1234/v1`. For llama.cpp, set `backend` to `llama_cpp` and use
the `llama-server` address (`http://127.0.0.1:8080/v1` by default; the port is
whatever you passed to `--port`). If authentication is enabled, put only the
environment variable name in `api_key_env`; keep its value out of this file.
The endpoint must be loopback HTTP. Orion checks `/v1/models` and verifies the
selected ID when Core starts. Restart Orion after changing the file. An
unreachable endpoint or missing model leaves Core available and Resident AI
shows the connection error.

## Orion-managed llama.cpp server

Instead of starting `llama-server` yourself, Core can own its lifecycle: it
starts the server when Core starts and stops it when Core stops. Add a
`llama_cpp` section next to the `llama_cpp` model host:

```json
{
  "schema_version": 4,
  "provider_mode": "external",
  "model_host": {
    "label": "llama.cpp",
    "backend": "llama_cpp",
    "endpoint": "",
    "model": "qwen2.5-coder-3b"
  },
  "llama_cpp": {
    "executable": "F:\\WORK_IN_PROGRESS\\llama.cpp-dual-gpu\\build-dual\\bin\\llama-server.exe",
    "model_path": "E:\\models\\qwen2.5-coder-3b.gguf",
    "port": 8094,
    "device": "CUDA1",
    "context": 8192,
    "startup_timeout_s": 300,
    "extra_args": [],
    "log_path": "",
    "auto_restart": true
  }
}
```

- `executable` and `model_path` are required together and must be absolute
  existing files. The process is launched with an argument list, never a shell,
  and is not controllable by model output.
- `endpoint` may be left empty: Orion derives it as
  `http://127.0.0.1:<port>/v1`. If both are set they must match exactly.
- `device` is passed to llama.cpp (`CUDA1` selects the GTX 980 here); `context`
  is the server context size. `extra_args` are passed verbatim after validation.
- `log_path` defaults to `<app data>\\logs\\llama-server.log`; it is truncated on
  each start and its tail is reported if startup fails.
- `auto_restart` (default `true`): if the owned process exits, Core restarts it
  with exponential backoff (2 s doubling to 60 s), at most 5 consecutive
  attempts. A run that stays healthy for 10 minutes resets the counter, and a
  manual Start resets it too. Adopted external servers are never restarted or
  killed. Failed restarts are reported in the `model_server` health check and
  the runtime status.
- The Model Manager page (embedded Core) shows the server state and offers
  Start/Stop; the operations run off the UI thread.
- The configured `model` id is passed as `--alias`, so `/v1/models` advertises
  the id Orion verifies.
- If a healthy server already answers on that port, Orion adopts it instead of
  starting a second process, and never kills an adopted server.
- The executable's dependent DLLs (for example the CUDA runtime) must be
  discoverable through `PATH` or live next to the executable.
- `llama_cpp` requires `model_host.backend` to be `llama_cpp`; any other backend
  with a `llama_cpp` section is rejected rather than silently ignored.

When `provider_mode` is `external`, Core composes the built-in local host and
creates a resident `ModelProfile` from this descriptor. The same host instance
is passed to `ModelManager`, `ModelPlanner` and the conversation manager, so
planning and chat use the selected model. Startup verifies the model is listed,
performs a health check and a small inference request. If the endpoint or model
is unavailable, Core remains available in `DEGRADED` state and exposes the
model error in its startup event and snapshot; it does not silently switch to a
mock. Generated chat text cannot execute tools directly; use the explicit
task-creation control and existing permission approvals.
