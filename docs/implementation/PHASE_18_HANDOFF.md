# Phase 18 handoff: Controlled workspace writes

- Date: 2026-11-27
- Branch: `integration/vertical-slice`
- Status: implementation complete; validation results recorded below

## Scope

Three real capabilities are composed beside the Phase 17 read-only filesystem
capabilities:

- `fs.create_text_file`: creates allowlisted UTF-8 text files, limited to 64 KiB,
  and fails if the target already exists. It writes and flushes a temporary
  sibling, then publishes it with an exclusive hard-link operation.
- `fs.replace_text_file`: replaces the complete text body of a supported file.
  The plan preparer adds the reviewed SHA-256 digest and shows a bounded unified
  diff. Execution verifies the digest again and preserves the former file in a
  `.orion-recovery-<id>.txt` sibling.
- `fs.create_directory`: creates one directory under an existing parent; it
  never recursively creates missing parent paths.

All three use configured workspace roots, reject traversal, sensitive names and
reparse points, require `files.write`, require persisted plan review and exact
one-time Permission Gateway approvals, and record lifecycle audit without file
contents. The plan digest covers normalized arguments, target digest and review
preview. Task results and review previews are carried through embedded and
remote Core task views. Experience capture remains redacted.

## Recovery and safety limits

In-process replacements serialize on bounded per-target lock stripes. The
executor's existing timeout/cancellation handling marks an outcome uncertain
if a handler does not return; write operations are not automatically replayed.
Cancellation is checked before publication/commit. A successful replacement
retains the old file so a user can inspect it and submit a separately reviewed
restoration. Temporary siblings use a recognizable `.orion-pending-*.txt` name
to aid manual inspection after abnormal process termination.

Windows uses `ReplaceFileW` for replacement with a backup. A portable fallback
uses two renames and attempts rollback. There is no general filesystem
compare-and-swap primitive in this implementation: a separate process can race
between the last digest check and replacement. See ADR-019. The implementation
does not add deletion, rename, arbitrary patch execution, shell execution or
unrestricted application launching.

## Validation evidence

Environment: Windows 11 x64, project `.venv`, Python 3.12.10, PySide6 6.12.0.

- **PASS** — focused cross-layer suite: 55 passed. Command:
  `.venv\Scripts\python.exe -m pytest tests/unit/test_filesystem_capabilities.py tests/unit/test_agent_tasks.py tests/unit/test_core_api_client.py tests/unit/test_core_state_provider.py tests/qt/test_command_centre_async.py tests/qt/test_runtime_wiring.py -q`
- **PASS** — complete suite: 790 passed. Command:
  `.venv\Scripts\python.exe -m pytest -q`
- **PASS** — repository Ruff: `.venv\Scripts\python.exe -m ruff check .`
- **PASS** — compile check: `.venv\Scripts\python.exe -m compileall -q src/orion scripts`
- **PASS** — offscreen Command Centre launch, 1440×900. Command:
  `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe scripts\smoke_launch.py --offscreen --page command_centre --output artifacts\milestone6-command-centre.png`
- **PASS** — Qt Command Centre review coverage verifies that the write preview
  is displayed before approval as part of the focused suite.
- **PASS** — isolated real-write smoke created, replaced and created a directory
  using approved tasks; the prior content was verified in the returned recovery
  backup. Command: `.venv\Scripts\python.exe scripts\smoke_filesystem_write_capabilities.py`
- **PASS** — `git diff --check`. Git emitted line-ending conversion warnings
  for existing modified files; no whitespace errors were reported.

No emulator/device or external Core deployment was needed for these local
filesystem capabilities. The narrow race with another process after the last
digest check remains documented as a limitation in ADR-019.
