# ADR-013: Honest, versioned Core token storage

> **Superseded in part by [ADR-021](ADR-021-credential-manager.md):** new
> standalone Core tokens prefer Windows Credential Manager. The versioned
> envelope, DPAPI fallback, plaintext honesty and no-secret-in-errors rules in
> this ADR still apply.

## Status

Accepted 2026-11-27.

## Context

The standalone Core authenticates its loopback API with a bearer token shared
through `<data-dir>/core.token`. The earlier format was raw plaintext with an
owner-mode attempt. On Windows, DPAPI can protect that token at user scope
without adding a dependency, but it can fail on some hosts or platforms; a
fallback must not be presented as protected.

## Decision

- `orion.core.tokens` writes a versioned binary envelope:
  `MAGIC | VERSION | MODE | REASON_LENGTH | REASON | PAYLOAD`.
  `MODE` is `D` (DPAPI) or `P` (plaintext); `REASON` records why the mode was
  chosen. The storage mode returned by `save_token` is the *actual* mode.
- On Windows, `CryptProtectData`/`CryptUnprotectData` are used through `ctypes`
  with `CRYPTPROTECT_UI_FORBIDDEN` and **without** `CRYPTPROTECT_LOCAL_MACHINE`,
  so the blob is user-scoped and decryptable by another process of the same
  user. No dependency is installed.
- If DPAPI is unavailable or fails, the token is written in plaintext with an
  explicit reason in the file header and the caller is told the mode is
  `plaintext`. A legacy raw token file remains readable and is reported as
  plaintext/legacy; it is never relabelled.
- Token bytes never appear in logs, exception messages, exception chaining or
  diagnostics. `inspect_token_file()` reports only mode and reason.
- Both standalone Core and remote Workstation use the same helper.

## Consequences

- Same-user local processes and elevated processes remain a residual local
  threat; do not run Core elevated. Windows Credential Manager is not used.
- A corrupted or empty token file fails closed with a typed error instead of
  producing an unauthenticated listener or a guessed token.
- Non-Windows hosts always use the documented plaintext fallback.

## Alternatives considered

- Windows Credential Manager: rejected for now because it adds an OS-specific
  credential lifecycle and a dependency; it remains a possible future ADR.
- Storing the token in UI settings: rejected because settings are plaintext
  JSON and readable by anything that can read the user profile.

## Security/privacy impact

DPAPI materially raises the bar against casual file reads; the explicit mode
marker prevents a false protection claim. No token is ever logged.

## Migration implications

Existing plaintext files are read unchanged. Newly created files use the
versioned envelope; no settings migration is needed.

## References

`src/orion/core/tokens.py`, `src/orion/core/__main__.py`, `src/orion/app.py`,
ADR-011 (remote Core client).
