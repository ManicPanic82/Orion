# ADR-019: Controlled workspace writes

- Status: Accepted for the current vertical slice
- Date: 2026-11-27
- Decision owners: Orion product owner and engineering

## Context

Phase 17 made workspace reads useful while keeping all handlers read-only.
Milestone 6 needs narrowly scoped file creation and modification without
introducing shell, arbitrary patches, deletion or broad filesystem access.
Phase 16 already provides reviewed plans, trusted capability metadata, exact
one-time Permission Gateway approvals and durable execution audit.

## Decision

Add three workspace capabilities: `fs.create_text_file`,
`fs.replace_text_file`, and `fs.create_directory`. They use the existing roots,
path checks, reparse protection, task executor and Permission Gateway.

All writes are high risk, require `files.write`, bind the target path as the
resource, and are non-idempotent. A trusted plan-preparation hook validates
targets before plan persistence. It shows a bounded proposed-content preview
for creation, a unified text diff for replacement, and a target summary for
directory creation. For replacement it adds the SHA-256 digest of the exact
current file bytes to the approved step arguments. That digest and the preview
are included in the plan digest. The executor checks the target digest again
before replacement and rejects stale targets.

Creation accepts only allowlisted UTF-8 text files, limits content to 64 KiB,
and publishes a flushed sibling temporary file with an exclusive hard-link
operation, so an existing path is never overwritten. Directory creation is
one level only and requires the parent directory to exist. Replacement accepts
a full proposed UTF-8 file body, not a patch program; it bounds both old and new
content, uses `ReplaceFileW` on Windows to atomically replace the target while
retaining the old file, and keeps a workspace-relative recovery copy. A
portable non-Windows fallback performs two renames and attempts rollback if
the second rename fails.

Every operation checks cancellation before publication/commit. A timeout during
a filesystem operation continues through the existing uncertain-outcome task
state; Orion does not blindly retry. Execution audit contains task/step IDs,
capability, target resource, outcome, an argument hash and a safe error code,
never the file body. Experience records continue to omit file content.

## Alternatives considered

- Expose arbitrary patch execution: rejected because patch programs are a
  second language requiring a separate parser, bounds and threat model.
- Allow overwrite on creation: rejected; create is strictly create-only.
- Modify without a content preview: rejected because the user must inspect the
  proposed change before approval.
- Modify without a recovery copy: rejected because replacement could otherwise
  destroy the prior content on an implementation or process failure.
- Add rename/delete or shell execution: rejected as outside this milestone.

## Consequences

- Write capabilities appear in the same Command Centre approval flow. The
  review preview is visible in embedded and remote Core modes.
- The previous file remains as `.orion-recovery-<id>.txt`; its path is returned
  to the user. Orion does not automatically delete backups.
- Target checks prevent changes made between review and execution. Windows does
  not provide a general compare-and-swap filesystem replacement primitive here;
  an unrelated OS process can still race a write in the narrow interval between
  the final digest check and the atomic replacement. In-process modifications
  serialize on bounded per-target lock stripes; Windows reparse/handle checks
  also reduce but cannot eliminate the external-process race.
- Content bounds and type allowlisting limit impact but do not make reviewed
  text harmless. The task owner remains responsible for reviewing the preview.
- No configuration schema or database migration is required; `providers.json`
  schema 3 roots are reused.

## Security and privacy impact

Writes are confined to configured roots, require plan review and an exact,
short-lived one-time gateway authorization, and cannot be invoked by model chat
text outside the task pipeline. Arguments and plan hashes bind exact content;
execution audit stores only a hash of arguments. Recovery files contain the
prior text and are visible in the workspace, so they follow the existing local
workspace and task-owner access model.

## References

- ADR-017, approval-driven capability execution
- ADR-018, read-only workspace filesystem capabilities
- `docs/operations/CONFIGURATION.md`, section 8.4
