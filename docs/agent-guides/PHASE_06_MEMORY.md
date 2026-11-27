# Agent Guide: Phase 6 — Persistent Memory

## Objective
Store and retrieve useful personal/project context independently of model identity.

## Prerequisites
SQLite migration/repository foundations and capture controls.

## In scope
- Memory record schema.
- Memory repository and manager.
- Scoped retrieval interface.
- Provenance, confidence, sensitivity, validity.
- Inspect/edit/delete/export UI.
- Project/conversation exclusions.
- Backup and restore.

## Implementation instructions
1. Treat memory as curated facts/preferences/decisions, not an unfiltered transcript archive.
2. Store provenance, source time, last verification, confidence, scope, sensitivity, and validity.
3. Separate temporary context from durable memory.
4. Support supersession and outdated status.
5. Retrieval must respect project scope, exclusions, deletion, and sensitivity policy.
6. Start with SQLite FTS or equivalent simple retrieval; define a replaceable interface before adding embeddings.
7. Provide user controls to inspect, correct, delete, pause capture, and exclude scopes.
8. Ensure deleted/excluded records are not returned by normal retrieval or selected for future training.
9. Back up database and test restoration.
10. Never store passwords, access tokens, or unrelated private content.

## Forbidden shortcuts
- No indiscriminate whole-chat retrieval.
- No memory derived from sensitive attributes.
- No model-specific memory format as the only store.
- No claim of secure deletion unless implemented and tested.

## Acceptance tests
- Create/search/update/delete memory.
- Scope and expiry filtering.
- Exclusion honoured.
- Model identity change does not affect memory.
- Backup restore reproduces expected records.
- Secret-like content is rejected or redacted by policy.

## Handoff
Document categories, retrieval ranking/filtering, deletion semantics, migration, and backup results.

## Implementation status (2026-11-27)

The manager, SQLite store, capture pause, exclusions, supersession, export and
backup/restore exist and are tested. The Workstation now has a **Memory** page
(`src/orion/ui/pages/memory.py` + `src/orion/ui/viewmodels/memory_vm.py`) that:

- lists real records with category, scope, sensitivity, confidence and provenance;
- filters by text, category, scope and supersession;
- corrects content, category, sensitivity, scope and provenance;
- soft-deletes and permanently deletes after explicit confirmation;
- pauses/resumes capture and shows the capture state;
- exports every stored state (including soft-deleted) to a user-chosen JSON file.

Restore is **not** exposed in the UI: it overwrites the live store and belongs
behind an explicit approval. Scope exclusion is displayed but cannot yet be
changed from the page. Soft-deleted records are not listed, matching the
manager's retrieval contract.
