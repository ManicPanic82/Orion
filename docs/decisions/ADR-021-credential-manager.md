# ADR-021: Prefer Windows Credential Manager for the Core token

- **Status:** Accepted
- **Date:** 2026-12-04
- **Extends:** ADR-013 (versioned Core token storage)

## Context

ADR-013 stores the standalone Core bearer token in a versioned envelope,
protected with user-scoped DPAPI, with an honest plaintext fallback. DPAPI is
sound but leaves a decryptable blob in a file beside the database. Windows
Credential Manager is the OS-native, per-user credential store and avoids
placing token material in the data directory at all.

## Decision

1. `save_token(..., prefer_credential_manager=True)` first writes the token as a
   generic Credential Manager credential for the current user. The credential
   target is `Orion/CoreToken/<sha256(abs-token-file)[:24]>`, so each Core data
   directory has an independent entry and no path is stored as a secret.
2. On success the token file contains only the target and a `C` mode marker in
   the existing ADR-013 envelope. The token itself is not written to the file.
3. If Credential Manager is unavailable or the write fails, the ADR-013 DPAPI
   path is attempted next, then the documented plaintext fallback. The stored
   mode and reason always report what actually happened.
4. When a write does **not** use Credential Manager, any previous credential for
   that target is deleted best-effort so a rotated token cannot remain readable
   through a stale entry.
5. `load_token` reads `C` files through `CredReadW`; a missing or unreadable
   credential raises `TokenFileCorruptError` and never falls back to a guessed
   token. Token bytes never appear in errors, logs or diagnostics.
6. The standalone Core opts in (`prefer_credential_manager=True`). Other
   callers keep the previous default so existing token files and tests are
   unchanged.

## Alternatives considered

- **Keep DPAPI-only.** Rejected as the default for new tokens: it leaves
  decryptable material in the data directory.
- **Make Credential Manager the unconditional default.** Rejected for now:
  it changes the storage behaviour of every `save_token` caller; the explicit
  opt-in keeps migration and test semantics clear.
- **Store the token in UI settings.** Rejected: settings are plaintext JSON.

## Consequences and trade-offs

- New standalone Core tokens are absent from the file system.
- Same-user processes can still read the credential; elevated processes and
  same-user malware remain a residual local threat.
- If Credential Manager is disabled by policy, Core falls back to DPAPI and
  reports `dpapi`, not a false security claim.
- A credential can become orphaned if the token file is deleted outside Orion;
  it is per-user and harmless but may be cleaned manually.

## Security and privacy impact

Token material is no longer written to disk in the normal Windows path. Error
messages, reasons and diagnostics contain only modes, target hashes and error
class names.

## Migration implications

Existing `D` (DPAPI) and `P` (plaintext) token files remain readable without a
rewrite. New standalone Core token files use `C` when Credential Manager works.
No database migration is needed.

## References

`src/orion/core/tokens.py`, `src/orion/core/__main__.py`,
`tests/unit/test_token_hardening.py`, ADR-013.
