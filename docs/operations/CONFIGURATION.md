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
| `providers.json` | **Opt-in** provider descriptors and automation scope | schema 1; `MOCK`; no roots/allowlist | `orion.config.providers.ProviderConfigurationStore`; strict keys, absolute paths, shell rejection, atomic write |
| `core.token` | Core loopback bearer token | created on first standalone Core start | `orion.core.tokens`; DPAPI on Windows with explicit plaintext fallback; mode/reason stored in file; legacy plaintext readable |
| `core.port` | Bound loopback port for remote Workstation | created by standalone Core | `orion.core.__main__`; removed on clean shutdown |
| `core.lock` | Exclusive single-Core marker | created by standalone Core | `CoreInstanceLock`; a second Core exits before touching handshake files |
| `events.db` | Append-oriented event notification archive | standalone Core only | `orion.core.event_archive.EventArchive`; WAL, namespaced migrations, redacted payloads |
| `orion.db` | Authoritative tasks, memories, experiences, permissions, learning, workflows | created by Core composition | versioned SQLite migrations in each subsystem; `workflows.store` restores reviewed state and spent budgets |

### 8.1 Provider selection is not provider activation

`providers.json` records **descriptors only** — labels, backend names and
absolute paths. It cannot carry a callable, a transport, a token or a
credential. Actual implementations are injected programmatically through
`build_default_services(...)` (`model_host`, `voice_stt`, `voice_tts`,
`delegation_provider`, `gaming_session`, `automation_config`).
Selecting `provider_mode="external"` without the matching injection raises
`ProviderConfigurationError`; no mock is substituted and no provider is
reported as connected. See ADR-012.

### 8.2 Automation scope

`providers.json` → `automation.approved_roots` and
`automation.allowed_executables` must be existing absolute paths; executables
must live inside a root, and unrestricted shells (`cmd`, `powershell`, `pwsh`,
`sh`, `bash`, …) are rejected. With no entries, `automation_service` is `None`
and no command can run. These checks precede, but never replace, per-action
`PermissionGateway` decisions.

### 8.3 Token storage honesty

`save_token()` returns the actual mode (`dpapi` or `plaintext`) and writes the
reason into the file. Windows DPAPI is user-scoped; same-user processes can
read it, elevated or other-user processes are a documented residual risk.
No token value is logged or included in an error. See ADR-013.

### 8.4 Event history

The in-memory `/events` buffer remains bounded and reports gaps; `events.db`
is a durable notification/export archive, **not** a second source of truth.
A reconnecting client reloads `/snapshot`. See ADR-014.

### 8.5 Precedence in practice

Compiled safe defaults → validated `providers.json`/`settings.json` →
explicit per-process keyword injections. Security-sensitive values cannot be
widened by environment variables or by model-generated configuration.
`ORION_DATA_DIR` only relocates the files; it does not authorise a provider.