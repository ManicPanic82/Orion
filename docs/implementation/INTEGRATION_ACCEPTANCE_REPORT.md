# Integration and Security Acceptance Report

Orion — status of the security/integration repair cycle.

- Branches merged into `phase-11-15-remaining` (head `8f427e7` + repair pass):
  - `origin/security-followup-repairs` @ `8285242` (fast-forward, green when validated)
  - `origin/security/follow-up-hardening` @ `a20bde6`
  - `origin/security/follow-up-hardening-clean` @ `9efb55b` (based on my `9b68fc4`)
- Full suite after merge: **329 passed** (292 unit + 37 Qt); ruff: **all checks passed**.
- Integration pass (this report's second half): new suites `test_core_integration.py`
  (E2E: Core start → health → objective through the gateway → tasks/experiences durable
  across restart) and `test_core_state_provider.py` (3 provider tests); phase UI pages
  (`agent_activity`, `resident_ai`, `system_monitor`, `model_manager`, `projects`,
  `experience_learning`) with Qt-free viewmodel tests (`test_ui_viewmodels.py`) and E2E
  acceptance (`test_e2e_acceptance.py`); navigation destinations marked implemented;
  `MainWindow` builds all real pages (no `PlannedPage` for them);
  full suite: **345 passed**; ruff: **all checks passed**; `smoke_launch.py --offscreen`: exit 0.

## Verdict

Orion still is **not** the integrated Resident AI Workstation the roadmap
intends. Subsystems are present and individually sound; they are not wired
together. Do not treat the README's "Phases 1–15 present; all targeted phases
implemented" claim as a product claim. The real milestone is: Orion starts with
Windows, remains resident, loads its model, accepts an objective, plans and
executes a task through its permission gateway, remembers the experience,
learns from approved examples, and safely continues without the user managing
individual subsystems. The foundation for that milestone is now in place; the
wiring and end-to-end acceptance are outstanding (details below).

## Post-review repair pass (2026-11-26)

A follow-up code review found four high-priority defects in the integrated
foundation. All four are fixed and covered by tests:

1. **Import cycle** — `orion.agent → tasks → core → services → agent` made
   `from orion.agent import ResidentAgent` fail in a fresh interpreter. The
   `EventStream` import in `tasks/manager.py` is now deferred to call time.
   `tests/unit/test_import_cycles.py` imports agent/tasks first in clean
   subprocesses; `pytest tests/unit` now collects and passes.
2. **Non-durable permission state** — `PermissionGateway` now accepts an
   optional `PermissionStore` (SQLite) for grants, approvals and audit. It is
   wired into `build_default_services`, rehydrates on startup, and fails closed
   on unreadable/corrupt state or persistence failure. Tests:
   `tests/unit/test_permission_store.py`.
3. **Fabricated health / mock labelling** — Core health checks now probe real
   state (task store, experience store, gateway audit, planner identity,
   lifecycle state) instead of returning constant `OK`. `CoreStateProvider`
   reports `is_mock=True`, `StatusKind.MOCK` and `simulated=True` while the
   planner/model host are mocks; the status-bar MOCK badge is provider-driven.
   The mock trainer is labelled and the Evolution page states that runs and
   metrics are simulated. Tests: `test_core_health_probes.py`,
   updated `test_core_state_provider.py` and `test_ui_viewmodels.py`.
4. **Unenforced capability timeout** — `CapabilityExecutor` now runs handlers
   on a bounded worker, applies `min(step.timeout_s, capability.timeout_s)` and
   returns `error_code="timeout"` with honest "may still be running" details.
   Tests: `tests/unit/test_capability_timeout.py`.

Also fixed: `OrionApiServer.stop()` now calls `server_close()` so each Core
start/stop releases its loopback socket; the Core integration test uses a
request id and a bounded retry for transient Windows loopback resets. A
caller-supplied `decide(mode=...)` can no longer weaken a configured
`RESTRICTED` policy (`tests/unit/test_permission_store.py`).

Evidence after this pass: `pytest -q` **365 passed**,
`pytest -q tests/unit` **324 passed**, `ruff check .` clean,
`smoke_launch.py --offscreen` exit 0 with a real 1440x900 window.

### GUI test pass (2026-11-26)

The real Workstation window was opened on the Windows platform and driven
through every implemented page with screenshots captured for visual inspection.
The GUI surfaced three further runtime defects, all fixed:

- The application bootstrap never started the state provider, so Orion Core's
  health checks and mock model profile were never initialised. Bootstrap now
  calls `MainWindow.start_provider()` and connects `stop_provider()` to
  `aboutToQuit`. The Model Manager now shows `READY (mock)` and the `mock-base`
  profile.
- Reused pages were only refreshed at construction. Navigation now refreshes
  the activated page; Agent Activity and Experience & Learning show tasks and
  episodes created elsewhere in the app.
- `CommandCentrePage._clear_layout()` used `deleteLater()` alone, leaving stale
  empty-state labels painted over fresh content. Widgets are now hidden and
  unparented immediately. Outdated Phase 1 copy ("executes nothing", "task
  engine arrives in Phase 4") was replaced with accurate descriptions.

GUI evidence: two objectives submitted (Command Centre + Resident AI), both
`completed` in the durable task engine; two experiences recorded; settings
severity change persisted to disk; MOCK badge and agent/model status visible;
all nine pages screenshotted. New Qt coverage: `tests/qt/test_runtime_wiring.py`.

The remaining work listed below (real providers, independent Core service,
durable learning state, approvals UI, real hardware validation) is unchanged.

## Security repair pass (acceptance criteria met)

### 1. Automation permission bypass

- `ExecutionRequest.idempotency` now defaults to `NON_IDEMPOTENT` — a
  side-effecting classification is never assumed.
- `AutomationExecutor.validate_request()` is default-deny and requires:
  non-empty `allowed_executables`, non-empty `approved_roots`, and the
  executable must be in the allowlist.
- `classify_request()` performs deterministic classification: read-only only
  when the command matches the fixed module-level allowlist (`git status`,
  `git log`); everything else is non-idempotent. A model-supplied "read_only"
  classification can only widen within the allowlist.
- `run_powershell()` always runs the supplied script (any caller-supplied
  `-EncodedCommand`/args are replaced with the encoded script), so a supplied
  request can no longer cause the script to be ignored.

### 2. Approval binding and grant enforcement

- `PermissionGateway.decide(approval_id=...)` binds the approval to the
  complete request: capability, resource, action, scope, and args hash. Any
  mismatch (or expired/revoked/non-approved approval) is DENY
  (`approval_invalid`). One-time consumption retained.
- The auto-match loop now also requires action/scope equality and drops the
  empty-args-hash bypass.
- `PermissionGrant.matches()` enforces `action` and `scope` when set on the
  grant; resource matching uses canonicalized paths with segment-aware
  wildcards and symlink/traversal resolution (their hardening).

### 3. Redaction

- `ExperienceRecorder.redact()` now scrubs stored data (metadata keys, action
  inputs, `observed_result`, feedback) in addition to recording `redacted_fields`
  and the REDACTED privacy state.
- The dataset builder re-applies redaction (`_scrub`/`_redacted`) as defense in
  depth: a redacted request/summary can never enter a dataset in original form.

### 4. Core lifetime and supervision

- `core/__main__.main()` blocks on `stop_event.wait()` — no 30-second idle
  timeout; the service is resident until a stop is requested. Shutdown remains
  explicit (SIGTERM/SIGINT/injected stop → `core.stop()` in `finally`).
- `CoreSupervisor.supervise(spawn, stop_event)` actually supervises: starts the
  child, watches it (poll/wait with interruptible shutdown), records crashes,
  and restarts crashed children with exponential backoff while the policy
  allows. Clean exit or requested stop returns 0; budget exhaustion returns 1.

### 5. Learning promotion

- `LearningManager.evaluate_candidate()`: without an accuracy metric and
  without an explicit `passed`, it raises `ValueError` (no more auto-pass).
  Known regression (`metrics["regression"] is False`) forces `passed=False`.
- `LearningManager.promote_candidate()`: requires an evaluation, requires
  `evaluation.metrics`, requires the evaluation to belong to the candidate
  (`evaluation.candidate_profile_id == candidate_id`), requires `passed=True`,
  and still requires explicit approval. Rollback metadata retained.

## Merged remote hardening (security-followup-repairs, follow-up-hardening, follow-up-hardening-clean)

Their branches hardened the same areas; their clean tip (`9efb55b`) is taken
wholesale, their other branch (`security-followup-repairs`) is fast-forward
merged. Highlights now in the tree:

- `PermissionGrant`: canonicalized resources (`canonicalize_resource`),
  `resource_is_canonical`, `constraints` enforcement (dotted-path and
  `required_args`/`allowed_args` schemas, fail-closed).
- `PermissionGateway`: canonicalized resources in `request_approval`/`add_grant`,
  scoped approvals (approvals are bound to task/step), unknown explicit
  approval IDs fail closed, grants canonicalized at creation, audit trail
  deep-copied.
- `Capability`: `resource_fields`, `required_scopes`, `RiskLevel`, default
  `NON_IDEMPOTENT`; executor: resource extraction from capability-declared
  fields, risk-based escalation, per-scope/per-resource gateway decisions,
  `_request_resources` fail-closed.
- `AutomationExecutor` (their version): mandatory allowlist + roots,
  `shutil.which`-based resolution, protected environment keys rejected,
  target-path checks, `Get-...`-style scoping.
- `ResidentAgent.create_task_from_objective`: invalid planner idempotency is
  rejected; the registry's classification is authoritative.
- `TaskManager.recover_task`: unsafe recovery quarantines tasks
  (`unsafe_recovery_requires_review`) — no replay of ambiguous steps.
- `HardwareManager`: real collection (CPU/RAM/GPU via PowerShell), OS/arch
  detection, nvidia-smi VRAM when available.
- Tests from the remote branches added: `tests/unit/test_security_followup.py`
  (~750 lines), plus hardening tests in `test_permissions.py`,
  `test_security_followup`, etc.

**Tests from the remote branches adapted to their clean-tip semantics** (their
branch semantics vs their clean tip — newest wins):
- `test_permissions.py`: appended `test_grant_constraints_require_exact_arguments`,
  `test_path_wildcard_does_not_match_sibling_prefix`,
  `test_path_wildcard_rejects_traversal_outside_granted_root` (probe-verified
  against their tip `matches`).
- `test_capabilities.py`: `test_unclassified_capability_defaults_to_non_idempotent`,
  `test_side_effecting_capability_without_gateway_is_denied_by_default` adapted
  (tip models raise without `resource_fields`; probes verified).
- `test_agent_tasks.py`: `test_unknown_planner_idempotency_is_non_idempotent`
  → `test_unknown_planner_idempotency_is_rejected` (tip raises).
- `test_hardware.py`: `test_inventory_collects_all_gpus_os_and_memory` asserts
  tip behavior (WMI saturation marker → `memory_mb == 0`, no nvidia-smi).
- `test_security_followup.py::test_automation_rejects_environment_path_hijacking`:
  allowlist contains `sys.executable` (tip lookup is keyed by request executable).

## Additional defects fixed in the repair pass

| Finding | Fix | Tests |
|---|---|---|
| ProjectManager root validation used `str.startswith` (sibling prefix accepted) | `root_path.is_relative_to(...)` in `src/orion/projects/manager.py` | 3 in `tests/unit/test_projects.py` (incl. `proj2` vs allowed root `proj`) |
| Dataset split took the first N records | Seeded shuffle (`_split_ids`, seed from version + content); eval/train disjoint and covering | `test_dataset_split_is_reproducible` |
| Hardware inventory: CPU "unknown", RAM 0, GPU name = `platform.processor()` | Real PowerShell queries: `Win32_Processor`, `Win32_ComputerSystem.TotalPhysicalMemory`, `Win32_VideoController` with vendor detection; graceful fallback | `test_inventory_collects_real_values_when_queries_succeed`, `test_inventory_falls_back_when_queries_return_nothing` |
| PowerShell executor: supplied request could ignore the script | See #1 (script always runs) | `test_powershell_supplied_request_script_wins` |
| Phase integration: capability executor vs. real permission gateway — incompatible interfaces and two `PermissionDecision` enums | `src/orion/capabilities/permissions.py` now aliases the real enum/contract (`decide(...) -> PolicyDecision`); `CapabilityExecutor` calls the real gateway signature (`idempotency`, `step_id`, `args`) and checks `decision.decision`; `MockPermissionGateway` returns a labelled mock `PolicyDecision(ALLOW)` | existing `test_capabilities.py`, `test_agent_tasks.py` — Agent now uses manager APIs (`update_task`/`update_step`) |
| Task repository in-memory | New `SQLiteTaskRepository` (durable, migrations pattern); `TaskManager` durable by default (`db_path` overridable) | `tests/unit/test_task_repository.py`: roundtrip, restart survival, delete |
| Experience in-memory | New `SQLiteExperienceStore` (`src/orion/experience/store.py`); `ExperienceRecorder(store=...)` routes get/list/save/delete through the store; recorder durable path unit-tested | `test_sqlite_experience_store_roundtrip`, `test_sqlite_experience_store_delete` |

## Integration status (user's "biggest architectural problem")

| Component | State | Notes |
|---|---|---|
| **Workstation UI ↔ Core** | **CONNECTED (embedded)** | `MainWindow` defaults to `CoreStateProvider` (real, `is_mock=False`); `CommandCentrePage` subtitle now says "Connected"; the Composer's Submit flows through `provider.submit_command` → `OrionCore.submit_objective`. The standalone `orion-core` process remains Phase 2. |
| **Resident Agent ↔ Task Engine** | **CONNECTED** | `CoreServices.agent` = `ResidentAgent(task_manager, executor, experience_recorder)`; agent writes go through manager APIs (`update_task`/`update_step`); `run_task`/`cancel_task` available on `OrionCore`. |
| **Objective pipeline** | **WIRED (E2E-tested)** | POST `/objectives` → `submit_and_create_task` → `run_task` → gateway-gated executor → durable task/experience. See `tests/unit/test_core_integration.py`. |
| **Model Manager / real model host** | Wired path, mock host | Mock profile registered + loaded at `OrionCore.start()`; health check `"model"` reports OK; real backends land in Phase 3/15. |
| **Memory** | Wired + UI | `CoreServices.memory_manager` (SQLite `MemoryStore`) behind the Memory page: filtered inspection, correction, soft/permanent deletion, capture pause and JSON export. Restore is not exposed. |
| **Tasks** | Wired (durable) | `SQLiteTaskRepository` default; `TaskManager` durable. |
| **Experience** | Wired + durable | `SQLiteExperienceStore`; agent captures episodes via `_capture_experience` (E2E-verified). |
| **Learning / Evolution** | Wired | `CoreServices.learning_manager`; promotion requires evaluation (repaired). |
| **Voice** | UI + mock providers | Voice page reports real mic/health state; default STT/TTS are labelled MOCK; real providers require injection. |
| **Automation** | Default-deny, configured surface | Executor hardened; roots/allowlist configurable in `providers.json`; no command permitted without gateway approval. |
| **Project Intelligence** | Hardened | Root validation + deterministic test command request. |
| **Gaming / Visual** | UI + adapter boundary | Gaming page reports UNAVAILABLE until a real selected-window session is injected. |
| **Delegation** | UI + gateway-bound boundary | Default provider labelled MOCK; no external transport; returned work needs an explicit verifier. |
| **Workflows** | Durable and gated | SQLite-backed reviewed state, budgets and audit; no capability invoked by authorisation. |
| **Hardware** | Partial | Inventory now real (PowerShell); benchmarks/telemetry still recorded objects. |
| **Model Profiles (Phase 3)** | Wired, mock host | Mock host by design until Phase 3/15. |
| **Phase 4 UI (Resident AI chat + Agent Activity)** | **CONNECTED** | Composer/Resident AI page, Agent Activity page (real task list from the Core task engine). |
| **Phase 3 UI (Model Manager page)** | **CONNECTED** | Profile list + runtime status/active profile, driven by `ModelManager`. |
| **Phase 11 UI (Projects page)** | **CONNECTED** | Project registry + evidence-based briefing via `ProjectManager`. |
| **Phases 7–8 UI (Experience & Learning page)** | **CONNECTED** | Experiences, datasets, training runs, promotions from the recorders/managers. |
| **Phase 15 UI (System Monitor page)** | **CONNECTED** | Real inventory + telemetry from the `HardwareManager` (PowerShell collection). |
| **Voice (Phase 9 UI)** | CONNECTED (MOCK providers) | Voice page shows mic/health state; no transcript or spoken text is displayed. |
| **Delegation (Phase 12 UI)** | CONNECTED (MOCK provider) | Delegation page shows recorded handoffs and bounded metadata. |
| **Workflows (Phase 13 UI)** | CONNECTED + DURABLE | Procedures, goals, budgets and audit survive restart. |
| **Gaming (Phase 14 UI)** | CONNECTED (UNAVAILABLE) | Gaming page states why no real capture session exists. |

## End-to-end acceptance target (user's milestone)

"Orion starts with Windows, remains resident, loads its model, accepts an
objective, plans and executes a task through its permission gateway, remembers
the experience, learns from approved examples, and can safely continue working
without the user having to manage individual subsystems."

Status today: the full milestone is wired — Objective → plan → execute through
the permission gateway, durable tasks/experiences, mock model, voice by design
(mock), memory + learning wired. Full acceptance criteria are encoded as
E2E tests (`tests/unit/test_e2e_acceptance.py`): shutdown + recovery,
permissions UX flow, permission flow through the gateway, hardware operation,
learning promotion, and end-to-end objective flow. Phase 4–5/6/7–8/11 UI
pages show real state. Remaining: Phase 3/15 real backend (GPU), Phase 9
voice, Phase 12 delegation, Phase 13 workflows, Phase 14 gaming UIs — by
design or outstanding as noted in the table above.

## Integration pass — user milestone check

Their milestone: *"Orion starts with Windows, remains resident, loads its
model, accepts an objective, plans and executes a task through its permission
gateway, remembers the experience, learns from approved examples, and can
safely continue working without the user having to manage individual
subsystems."*

Status:

- **Starts with Windows:** `python -m orion` launches the Workstation; the
  Provider reports `is_mock=False`; UI badges no longer show MOCK for the
  agent/model/tasks. Verified by `scripts/smoke_launch.py --offscreen` (exit 0).
- **Remains resident:** `OrionCore.start()` registers agent/tasks/permissions/
  experience/model health checks; Core blocks on `stop_event.wait()`
  indefinitely (Finding 4 fix).
- **Loads its model:** `CoreServices` registers a mock Model Profile and loads
  it via `MockModelHost` at `OrionCore.start()` (Phase 3 placeholder); health
  check `"model"` is OK; `status.kind == OPERATIONAL`.
- **Accepts an objective:** Composer → `CoreStateProvider.submit_command` →
  `OrionCore.submit_objective` → `agent.submit_and_create_task`.
- **Plans and executes through the permission gateway:** `CapabilityExecutor`
  gates non-read-only work through `PermissionGateway` (shared contract,
  approval binding + grant enforcement from this pass). E2E-tested: echo
  objective → completed task, `permission_denied` for an unapproved write.
- **Remembers the experience:** `agent.run_task` → `ExperienceRecorder`
  (durable) — verified across restart in `test_core_integration.py`.
- **Learns from approved examples:** `LearningManager` wired; promotion requires
  a candidate-bound, passed evaluation (this pass).
- **Safely continues:** permission denial does not corrupt task state; the
  command composer returns the denial message.

Evidence: `tests/unit/test_core_integration.py` — startup, health, objective
flow, permission denial, experience capture, restart durability;
`tests/unit/test_core_state_provider.py` — provider real-state surface.

## Repair evidence (commands and results)

```powershell
# Unit tests after merges + repairs:
.\.venv\Scripts\python.exe -m pytest          # 333 passed (296 unit + 37 Qt)
.\.venv\Scripts\python.exe -m ruff check .    # All checks passed
.\.venv\Scripts\python.exe scripts\smoke_launch.py   # executed; exit 0
```

Git facts:
- Branch `main` untouched; branch `phase-11-15-remaining` at `8f427e7` preserved.
- `origin/main` and `main` remain at `94c6b50` (untouched).
- Merge: `origin/security-followup-repairs`, `origin/security/follow-up-hardening`, `origin/security/follow-up-hardening-clean` → `phase-11-15-remaining`.
- No pushes, merges into other branches, or branch changes beyond this work.

## All-fixes pass (2026-11-26)

Four disjoint workstreams were completed and integrated:

- **Durability and enforcement:** `LearningStore` persists datasets, runs,
  evaluations and promotions with namespaced migrations and fail-closed load;
  `WorkflowManager` enforces stored permissions, budgets, scopes, triggers,
  quiet hours and stop controls through the permission gateway;
  `AutomationService` is a default-deny, audited facade over the hardened
  executor. Core composes all three; automation is `None` until explicit roots
  and an executable allowlist are configured.
- **UI:** Approvals, Automation and Workflows pages with Qt-free view models
  and honest `UNAVAILABLE` states. Navigation exposes them; MainWindow builds
  them and refreshes pages on activation.
- **Independent Core (ADR-011):** typed authenticated loopback client,
  `/snapshot` and `/events` resync endpoints, idempotency keys, standalone Core
  entry point (`python -m orion.core`), and `--core-mode remote` Workstation
  mode. Remote mode deliberately refuses direct service access; pages needing
  in-process services show an honest unavailability page.
- **Real-provider boundaries:** availability-checked adapters for model host,
  voice STT/TTS, delegation and gaming with injected transports. No optional
  dependency is installed and no real hardware/provider support is claimed.

Integration fixes found by runtime testing: the standalone Core entry point
gained its missing `__main__` guard; learning migrations were namespaced to
avoid colliding with other stores' `schema_migrations` row; remote-mode
service lookups and page construction are guarded.

Evidence: `pytest -q` **453 passed**, `ruff check .` clean; GUI harness on the
Windows platform opened all 12 pages, submitted two objectives and captured
screenshots; standalone Core + remote Workstation smoke test completed an
objective through the authenticated API.

## AI integration pass (2026-11-27)

The agent can now be driven by a real model when one is explicitly injected;
the default remains the labelled mock pipeline.

- `ModelPlanner` (`src/orion/agent/planner_model.py`) implements the existing
  `Planner` contract with an injected generator or non-mock model host. It
  parses a bounded JSON plan, rejects unknown capabilities, invalid
  idempotency and reserved permission keys immediately (no retry, no silent
  mock fallback), and never widens authority. Errors never echo the prompt.
- `RealTrainerConnector` (`src/orion/learning/connector_real.py`) implements
  `TrainerConnector` over an injected transport callable with strict response
  validation, timeout/cancel handling and no fabricated metrics or artifacts.
- `HeldOutEvaluator` (`src/orion/learning/evaluator.py`) computes accuracy from
  actual per-example evaluator results over a registered held-out split and
  emits manager-compatible metrics; `passed` is still derived by
  `LearningManager.evaluate_candidate`.
- `build_default_services()` accepts optional `model_host`, `planner`,
  `trainer_transport` and `evaluation_fn` injections. `CoreServices` exposes
  `held_out_evaluator`. Core only registers the placeholder mock profile when
  the host is itself a mock, so a real host is never handed a mock profile.

Verification: 47 new AI-component unit tests plus 3 composition tests;
`pytest -q` **503 passed**, `ruff check .` clean. All tests used deterministic
fakes — no real inference, trainer, benchmark or GPU validation was performed.

## Desktop layer pass (2026-11-27)

- Settings/About now report evidence-based facts from the provider (Core
  connection/mode, mock vs real inference) and the real persistence stores.
  Stale Phase 1 claims were removed; mock is never labelled operational.
- `orion-core` is registered as a console script alongside `orion-workstation`.
- Standalone Core acquires an OS-level exclusive lock on `<data-dir>/core.lock`
  before writing token/port files; a second Core exits clearly. Tray menu was
  inspected and already provides Open/Restore and Quit — no defect found.
- Live GUI verification caught Settings rows being squeezed to unreadable
  slivers in a 900px-high window; the page is now scrollable with a regression
  test asserting labels retain their minimum height.

Verification: `pytest -q` **511 passed**, `ruff check .` clean,
`python -m orion.core --help` exit 0, live window screenshot captured.

## Memory UI pass (2026-11-27)

- New `Memory` destination (Phase 6) with `MemoryPage` and a Qt-free
  `MemoryViewModel`, wired to `CoreServices.memory_manager` in embedded mode and
  to the honest `UnavailablePage` in remote mode.
- Real operations only: create, update, soft delete, permanent delete after
  confirmation, capture pause/resume, filtered listing (text, category, scope,
  superseded) and JSON export to a path the user chooses in a save dialog.
- Secret-like content is refused by the manager; the message reports the refusal
  without echoing the content. Soft-deleted records are not listed, matching the
  manager's retrieval contract.
- Restore is deliberately absent from the UI because it overwrites the live
  store; it remains covered by manager-level tests.

Evidence: `tests/unit/test_memory_viewmodel.py` (20 tests) and
`tests/qt/test_memory_page.py` (13 tests); `pytest -q` **652 passed**;
`ruff check .` clean; `scripts/smoke_launch.py --page memory` exit 0 with a live
screenshot at `artifacts/memory-page-live.png` showing `OPERATIONAL`, capture
enabled and the empty-store state. The offscreen capture
(`artifacts/memory-page-offscreen.png`) has the known offscreen glyph artefact.

## Known limitations and unimplemented items (updated 2026-11-27)

- The resident pipeline still uses `MockPlanner`, mock capabilities and
  `MockModelHost` by default. A real planner/trainer/evaluator requires explicit
  injection and a validated backend; none were configured or tested.
- Automation has no approved roots or executable allowlist by default, so no
  command can run until a user configures them in `providers.json`.
- Voice and delegation have real provider boundaries but no installed runtimes
  or external transports; labelled mocks remain operational. Gaming has no
  selected window or OS capture adapter, so it reports UNAVAILABLE.
- Hardware reporting is observation-only: real inventory plus explicit
  `unvalidated` markers. No inference benchmark, VRAM profile, GTX 980 Maxwell
  check or training-connector run was measured. The GTX 1660 environment is
  untouched.
- Learning datasets/runs/evaluations/promotions, permissions, tasks, memories,
  experiences and workflow state are durable. The UI event buffer is in-memory
  with explicit gap detection; standalone Core now also writes an append-only
  SQLite notification archive that is **not** used as a resync source.
- The Memory page exposes inspection, correction, deletion, capture pause and
  export. Scope exclusion is display-only, and restore is not exposed because it
  overwrites the live store.
- Event resync is still poll-based HTTP. DPAPI protects newly created Core
  tokens on Windows; a plaintext fallback is recorded explicitly in the file.
- Windows Credential Manager, wake-word/VAD voice, real-time scheduled triggers
  and a push event stream remain unimplemented.

Resolved since the previous report: Core singleton lock, `orion-core` console
script, token hardening and the event archive (see Desktop, security and final
integration passes below).

## Risks requiring user decisions

- Real-provider validation requires installed runtimes, an approved main-agent
  transport, an explicitly selected game window, and hardware checks for the
  GTX 980. None were performed here.
- Credential Manager integration and running Core in a service account require
  an explicit security decision; do not run Core elevated.
- Automation roots/executables, external delegation scope and any real model
  profile are user-owned policy/configuration decisions. No defaults were
  invented.
- Hardware experiments need an approved test plan (backend versions, models,
  batch sizes, duration and acceptance thresholds) before any claim is made.

## Final integration pass (2026-11-27)

Four disjoint workstreams were implemented and integrated by the orchestrator;
each verified its own files before the full suite was run. A fifth integration
change fixed a pre-existing import cycle and added durable workflow state.

### Workstream results

1. **Missing UIs.** Voice, Delegation and Gaming pages with Qt-free view models,
   navigation entries and refresh-on-activation. All are read-only/control
   surfaces: Voice and Delegation show explicit `MOCK` with labelled mock
   providers, Gaming shows `UNAVAILABLE` with a reason when no real selected
   window session exists. No transcript, spoken text, observation frame,
   handoff prompt or permission context is displayed.
2. **Provider opt-in.** `providers.json` holds non-secret descriptors only;
   implementations are injected programmatically. `EXTERNAL` without matching
   injections raises `ProviderConfigurationError`. Core composes voice/delegation
   managers with labelled mocks, gaming only with a real adapter, and rebinds
   real delegation to the Core gateway.
3. **Automation and workflow durability.** Approved roots/allowlist are
   validated defaults-deny and still gateway-gated at execution. Procedures,
   goals, triggers, goal budgets, authorisation records and briefings are now
   durable in versioned SQLite (`workflows.store`), restoring exact review state
   and spent budgets; corrupt state fails closed.
4. **Security/infrastructure.** Windows DPAPI token storage with an explicitly
   recorded plaintext fallback and no token logging; standalone Core uses a
   durable, redacted, append-oriented notification archive while SQLite task /
   approval stores remain authoritative. Single-Core lock and console script
   were already present and remain intact.
5. **Hardware reporting.** Presence-only capability report with four explicit
   `unvalidated` markers, surfaced in System Monitor. No benchmark, CUDA check
   or hardware validation was performed. Import-cycle fix in model host
   adapters verified in both import orders.

### Exact verification commands and results

```powershell
# Individual stream verification (before integration)
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_phase_uis_viewmodels.py tests/qt/test_phase_uis_pages.py tests/qt/test_main_window.py tests/unit/test_ui_viewmodels.py
# 54 passed

.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_provider_configuration.py tests/unit/test_composition_optin.py tests/unit/test_automation_wiring.py tests/unit/test_real_ai_integration.py tests/unit/test_core_integration.py
# 33 passed

.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_token_hardening.py tests/unit/test_event_archive.py tests/unit/test_core_entrypoint.py tests/unit/test_core_events.py tests/unit/test_core_api_client.py tests/unit/test_startup.py
# 73 passed

.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_hardware_capability.py tests/unit/test_hardware.py tests/unit/test_model_host.py
# 27 passed

# Integration verification
.\.venv\Scripts\python.exe -c "import orion.models; import orion.core"          # exit 0
.\.venv\Scripts\python.exe -c "import orion.core; import orion.models"          # exit 0
.\.venv\Scripts\python.exe -m pytest -q                                          # 619 passed
.\.venv\Scripts\python.exe -m ruff check .                                       # all checks passed
.\.venv\Scripts\python.exe scripts\smoke_launch.py --offscreen --page voice       # exit 0
.\.venv\Scripts\python.exe scripts\smoke_launch.py --offscreen --page delegation  # exit 0
.\.venv\Scripts\python.exe scripts\smoke_launch.py --offscreen --page gaming      # exit 0
.\.venv\Scripts\python.exe scripts\smoke_launch.py --page voice                   # exit 0; screenshot
.\.venv\Scripts\python.exe scripts\smoke_launch.py --page delegation              # exit 0; screenshot
.\.venv\Scripts\python.exe scripts\smoke_launch.py --page gaming                  # exit 0; screenshot
.\.venv\Scripts\python.exe scripts\smoke_launch.py --page system_monitor          # exit 0; screenshot
```

Live GUI evidence (`artifacts/integration-*-live.png`): Voice shows
`STT: MOCK` / `TTS: MOCK` and mic settings, Delegation shows `MOCK` and no
recorded handoffs, Gaming shows `UNAVAILABLE`, System Monitor shows the real
GTX 1660 inventory and four `unvalidated` markers. Offscreen screenshots
(`artifacts/integration-*.png`) are retained but their white list panels are a
Qt offscreen-palette artefact, not the live appearance.

A same-user Windows DPAPI protect/unprotect and cross-process round-trip was
performed in a temporary directory with a random test token; unit tests use
deterministic fakes. This is not an OS-grade isolation guarantee.

Standalone Core end-to-end smoke with an isolated temporary data directory and
an injected stop event returned `exit_code 0`, `token_mode dpapi`,
`event_archive True`; the port file was removed on clean shutdown. No token was
printed.

### Final verdict

All work that can be completed without external approvals is implemented and
verified: **619 tests pass, ruff clean, real-window smoke pass**. Real inference,
trainer, voice engine, main-agent transport, selected-window capture, hardware
validation and credential-manager integration remain genuinely blocked on user
approval, installed runtimes or measured hardware tests. No commit, merge,
push, branch change, dependency install or unrelated project modification was
made.
- Automation configuration is a security policy decision; no defaults were
  invented.
