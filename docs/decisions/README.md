# Architecture Decision Records

Architecture Decision Records (ADRs) capture decisions that materially affect system structure, safety, dependencies, or long-term maintenance.

## Status vocabulary

- **Proposed:** Under discussion; not yet binding.
- **Accepted:** Approved baseline.
- **Superseded:** Replaced by a later decision.
- **Deprecated:** No longer recommended, retained for historical context.

## Accepted baseline decisions

| ID | Decision | Status |
|---|---|---|
| [ADR-001](ADR-001-integrated-agent.md) | One integrated resident agent | Accepted |
| [ADR-002](ADR-002-independent-core.md) | UI separate from background Core | Accepted |
| [ADR-003](ADR-003-permission-gateway.md) | Deterministic permission gateway | Accepted |
| [ADR-004](ADR-004-model-profiles.md) | Atomic base-model + adapter profiles | Accepted |
| [ADR-005](ADR-005-memory-learning-separation.md) | Separate memory, experience, and training | Accepted |
| [ADR-006](ADR-006-mock-first.md) | Mock-first integration strategy | Accepted |
| [ADR-007](ADR-007-sqlite-persistence.md) | SQLite as initial authoritative store | Accepted |
| [ADR-008](ADR-008-windows-first.md) | Windows-first development | Accepted |
| [ADR-009](ADR-009-tray-residency.md) | Tray residency; window close hides, tray owns quit | Accepted |
| [ADR-010](ADR-010-login-autostart.md) | Per-user login autostart with explicit consent | Accepted |
| [ADR-011](ADR-011-remote-core-client.md) | Remote Core client mode with snapshot/event resync | Accepted |
| [ADR-012](ADR-012-opt-in-provider-configuration.md) | Opt-in provider descriptors with programmatic injection | Accepted |
| [ADR-013](ADR-013-core-token-storage.md) | Versioned DPAPI token storage with honest plaintext fallback | Superseded by ADR-021 |
| [ADR-014](ADR-014-event-archive.md) | Durable event archive; authoritative state remains in SQLite | Accepted |
| [ADR-015](ADR-015-capability-reporting.md) | Hardware capability reporting observes, never validates | Accepted |
| [ADR-016](ADR-016-resident-ai-local-inference.md) | Local OpenAI-compatible inference for Resident AI | Accepted |
| [ADR-017](ADR-017-approval-driven-capability-execution.md) | Review and approve capability plans before execution | Accepted |
| [ADR-018](ADR-018-read-only-filesystem-capabilities.md) | Read-only workspace filesystem capabilities | Accepted |
| [ADR-019](ADR-019-controlled-workspace-writes.md) | Controlled workspace writes | Accepted |
| [ADR-020](ADR-020-push-event-stream.md) | Push Core events to the embedded Workstation UI | Accepted |
| [ADR-021](ADR-021-credential-manager.md) | Prefer Windows Credential Manager for the Core token | Accepted |

## Adding an ADR

Create a numbered file with:
- Title and status.
- Context/problem.
- Decision.
- Alternatives considered.
- Consequences/trade-offs.
- Security/privacy impact.
- Migration implications.
- Date and references.

Do not silently rewrite an accepted ADR. Supersede it with a new ADR and update architecture/roadmap references.
