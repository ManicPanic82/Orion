# ADR-012: Opt-in provider configuration with injected callables

## Status

Accepted 2026-11-27.

## Context

Phase 3/8/9/12/14 boundaries exist for a real model host, trainer/evaluator,
voice STT/TTS, main-agent delegation and selected-window gaming capture. The
default build must remain mock-first and fail closed: a JSON document cannot
safely express a transport callable, and a user must never believe a mock is
connected. Automation additionally needs explicitly configured roots and an
executable allowlist before any process may run.

## Decision

- Add a versioned document at `<data-dir>/providers.json`
  (`orion.config.providers.ProviderConfiguration`, schema version 1). It holds
  only non-secret descriptors: provider mode (`MOCK` default, `EXTERNAL`
  opt-in), bounded labels/backend names/absolute paths, and automation roots
  and allowlisted executables.
- Transports, adapters and model backends are **injected programmatically** via
  keyword-only arguments to `orion.core.services.build_default_services`.
  The file never stores callables, credentials, tokens or secrets; unknown
  fields and newer schema versions are rejected rather than ignored.
- `EXTERNAL` mode with a configured descriptor but no matching injection raises
  `ProviderConfigurationError`. No mock is substituted and no provider silently
  becomes "connected".
- Automation roots must be existing absolute directories; allowlisted
  executables must be existing absolute files inside a root, and unrestricted
  shells are rejected. These checks are in addition to — never instead of —
  `PermissionGateway` decisions at execution time. Absent configuration leaves
  `automation_service=None` (default-deny).
- Real delegation providers are rebound to the Core `PermissionGateway` during
  composition, so an external agent cannot inherit a wider authority than the
  local task it belongs to. Gaming stays `None` until a real selected-window
  adapter is injected.

## Consequences

- There is no UI control that enables an external provider; enabling one
  requires a deliberate configuration edit plus code-level injection.
- Mocks remain labelled `is_mock=True`; Voice and Delegation surfaces render
  `MOCK`, and Gaming renders `UNAVAILABLE` until a real adapter exists.
- Separate helper objects (`ProviderConfigurationStore`,
  `automation_config_from_providers`) are the only supported way to read/write
  the document; writes are atomic and validated.
- No runtime, hardware, network or main-agent support is claimed by this
  decision; validation remains a separate user/hardware task.

## Security/privacy impact

Default-deny is preserved. Configuration cannot widen a permission grant,
cannot supply a callable from data, and cannot carry secrets into a plaintext
file. External transfer and process execution still pass through the gateway.

## Migration implications

New optional file; absence means schema-1 MOCK/default-deny. No existing
settings document changes.

## References

`src/orion/config/providers.py`, `src/orion/core/services.py`,
`src/orion/automation/wiring.py`, ADR-006 (mock-first), ADR-003 (gateway).
