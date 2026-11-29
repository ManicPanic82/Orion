# ADR-018: Read-only workspace filesystem capabilities

- Status: Accepted for the current vertical slice
- Date: 2026-11-27
- Decision owners: Orion product owner and engineering

> Phase 17 read-only baseline. The initial write-scope restriction below was
> extended by [ADR-019](ADR-019-controlled-workspace-writes.md); the read
> capabilities and their boundaries remain in force.

## Context

Milestone 5 needs a first useful real capability while preserving the task review
and deterministic Permission Gateway boundary established in Phase 16. General
filesystem access, mutation and execution would be disproportionate and unsafe
for this initial step.

## Decision

Register four read-only operations: list a directory, inspect file metadata, read
a supported text file and search supported text files. By default, roots are
limited to a dedicated `workspace` directory under the application data
directory. A user may explicitly configure up to the validated root limit using
existing absolute directories in `providers.json`.

Every operation rejects paths outside configured roots, parent traversal,
reparse points (including symlinks and junctions), sensitive path-name patterns,
unsupported/binary content and operations exceeding fixed size/count limits.
Reads are text-only and credential redaction uses common recognizable patterns.
Each capability is medium risk, requires the `files.read` scope, binds the
reviewed resource to its path, and is executed only after the existing task-plan
review and exact, one-time Permission Gateway approval. Execution lifecycle
records store hashes and identifiers rather than returned file content.
Experiences store only a redacted result. Bounded task results remain visible to
the user who requested the task.

## Alternatives considered

- Keep all handlers mocked: safe but does not deliver a useful real capability.
- Add arbitrary filesystem access or mutation: rejected because it expands
  scope and risk beyond a first vertical slice.
- Require every user to configure a root: rejected in favour of an isolated,
  explicit dedicated workspace that avoids granting broad home-directory
  access by default.

## Consequences

- Core creates `<data-dir>/workspace` when no additional roots are configured.
- Invalid configured roots fail closed at configuration validation/startup.
- The UI can retrieve actual bounded results through embedded and remote task
  state.
- Reparse and final-handle checks reduce path redirection races on Windows; they
  do not protect against a malicious process with equivalent filesystem access
  or guarantee an immutable snapshot while a file is concurrently modified.
- Redaction patterns are heuristic. Users must review sensitive content before
  asking Resident AI to process it.
- No capability writes, renames, deletes or executes filesystem content.

## Security and privacy impact

Access is opt-in by task plan and explicit approval, constrained to configured
roots and bounded in output. Sensitive path patterns are excluded and common
credential strings are redacted before results are returned. Filenames and
requested content may still reveal private information; results are retained
with task state under the existing Core database retention model.

## Migration implications

Provider configuration advances to schema version 3 and adds
`filesystem.allowed_roots`. Versions 1 and 2 load with no additional roots and
upgrade to the current schema on save. No database migration is required.

## References

- Phase 16 plan review and Permission Gateway controls
- `docs/operations/CONFIGURATION.md`, section 8.4
