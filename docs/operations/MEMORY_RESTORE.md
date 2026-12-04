# Memory restore decision

## Decision
Memory restore is **deliberately not exposed in the Workstation UI**.

## Reason
Restore overwrites the live authoritative SQLite store. A mistaken restore can
destroy newer memories, approval state relationships, or capture settings. The
manager-level restore path remains covered by tests, so recovery is available
to operators through a deliberate, reviewed operation rather than a UI click.

## Current UI behavior
- The Memory page supports inspection, filtering, correction, soft deletion,
  permanent deletion with confirmation, capture pause/resume, JSON export, and
  editable scope exclusion (exclude/include a scope by name).
- Scope exclusions and capture state persist under the application data
  directory in `memory_settings.json`. A corrupt settings file fails closed:
  capture is paused and no scopes are excluded until the operator fixes it.

## Future work
- Add a preview/diff showing what restore would replace.
- Require explicit typed confirmation and a fresh backup before restore.
- Re-evaluate UI exposure only after those safeguards exist.
