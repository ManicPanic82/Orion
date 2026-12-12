# Orion Implementation Roadmap

## Delivery strategy

Build Orion as a sequence of working, testable vertical slices. Establish architecture and contracts first, then deliver a small operational system before adding advanced capabilities.

Do not parallelise phases that depend on unfinished contracts. A phase is complete only when its acceptance tests pass and its documentation is updated.

## Phase 0 — Architecture baseline

**Scope:** Product and engineering documentation only.

Deliverables:
- Product vision and boundaries.
- System architecture.
- Agent rules.
- Subsystem guides.
- Data, API, security, and testing contracts.
- Architecture decision records.

Exit criteria:
- A new agent can identify the current phase and its scope from repository docs.
- Major component boundaries and safety invariants are explicit.
- No application functionality is claimed as implemented.

## Phase 1 — Project foundation and Operations Centre

**Goal:** A polished, navigable PySide6 shell with honest mock state.

Implement:
- Python project metadata and supported version policy.
- Application entry point and configuration.
- Main window, navigation, theme, reusable components.
- Command Centre page.
- Task/status panels with explicit MOCK labels.
- Main command input (local mock submission only).
- Expandable activity console.
- Settings persistence.
- Unit tests for configuration and view-model/state behaviour.

Do not implement real inference, automation, voice, learning, or a background service.

Exit criteria:
- Starts using documented PowerShell instructions.
- Navigation and basic interactions work.
- Settings survive restart.
- Mock state is visibly marked.
- Tests pass on the target Windows environment.

## Phase 2 — Orion Core background process

**Goal:** UI-independent service lifecycle.

Implement:
- Core process entry point.
- Supervisor and health reporting.
- Loopback-only local API.
- Local session/authentication design.
- Structured request validation.
- Event stream and reconnect/resync.
- Tray client and lifecycle controls.
- Graceful shutdown and crash detection.

Exit criteria:
- Core runs without UI.
- UI can disconnect/reconnect.
- Closing UI does not stop Core.
- Service health and event state are real.
- Restart does not duplicate active tasks.

Start as a supervised ordinary process. Do not register a Windows Service until a tested installation/update/uninstall design justifies it.

## Phase 3 — Model Manager and Model Profiles

**Goal:** One user action loads a complete, validated model configuration.

Implement:
- Versioned profile schema.
- Profile repository and UI.
- Mock model-host adapter.
- Runtime interface and typed errors.
- Base/adapter compatibility validation.
- Atomic load/unload lifecycle.
- Health-check inference and state reporting.

Exit criteria:
- Valid mock profile loads.
- Missing required adapter fails.
- Incompatible profile fails.
- Partial load is cleaned up.
- No false READY state.

**Implementation status (2026-11-27):** mock profile lifecycle and profile UI are
wired. A conservative real-backend capability probe exists, but no inference
backend has been configured or validated; the real host remains fail-closed.
Exit criteria involving a real backend are **not met**. See ADR-015.

## Phase 4 — Resident Agent and Task Engine

**Goal:** Accept an objective and track a controlled multi-step task.

Implement:
- Agent interface.
- Objective intake and clarification state.
- Task and task-step state machines.
- Planner abstraction.
- Capability registry.
- Mock capability executor.
- Cancellation, progress, result verification.
- Persistent task history.

Exit criteria:
- Objective creates a durable task.
- State transitions are validated.
- Mock steps run and produce observations.
- Cancellation is effective.
- UI displays authoritative task state.

**Implementation status (2026-11-27):** task execution claims are atomic per
task, independent tasks can run concurrently, and state transitions reject
illegal or terminal reruns. Cancellation remains requested until execution
returns; timeouts with a possibly live handler are paused and quarantined for
reconciliation. Command Centre submissions, refreshes and cancellations run
off the Qt thread in embedded and remote Core modes. Remote mode exposes its
supported task surface in Command Centre; in-process-only pages explain their
availability boundary. Device/UI and non-cooperative-handler behavior still
requires the broader platform validation appropriate to later phases.

## Phase 5 — Adaptive Autonomy and Permission Gateway

**Goal:** Deterministic control of all side effects.

Implement:
- Assist, Supervised, Independent, Restricted modes.
- Permission scopes and resource matching.
- Risk classification.
- Approval request lifecycle.
- Audit trail.
- Emergency pause/cancel/stop controls.
- Policy simulation tests.

Exit criteria:
- Every side-effecting tool invocation is gated.
- Denials cannot be overridden by the model.
- Missing permission never becomes allowed due to autonomy mode.
- Gateway failure blocks side effects.
- Approval is scoped, expiring where appropriate, and auditable.

## Phase 6 — Persistent Memory

**Goal:** Durable, searchable, user-controllable personal knowledge.

Implement:
- SQLite migrations and repositories.
- Memory schema and sensitivity labels.
- Capture controls and exclusions.
- Retrieval interface.
- Inspect/edit/delete/export.
- Backup and restore.

Exit criteria:
- Memory survives model/service restart.
- Scope and provenance are visible.
- Excluded/deleted items are not returned in normal retrieval.
- Restore is tested.
- Sensitive data is excluded from ordinary logs.

**Implementation status (2026-11-27):** the manager and SQLite store are wired
into Core and the Workstation now has a Memory page: real listing and filtering,
correction, soft and permanent deletion with confirmation, capture pause/resume,
and JSON export to a user-chosen path. Restore is deliberately not exposed in the
UI because it overwrites the live store; it remains covered by manager-level
tests. Scope exclusion is displayed but cannot yet be changed from the page.

## Phase 7 — Experience Recorder

**Goal:** Capture useful task episodes without indiscriminate surveillance.

Implement:
- Episode schema.
- Objective/plan/action/observation/outcome capture.
- User feedback and corrections.
- Success/failure/partial/inconclusive classification.
- Capture pause and exclusions.
- Review UI and eligibility status.

Exit criteria:
- Experiences trace to tasks.
- Failure is not labelled as positive success.
- Capture controls are honoured.
- Sensitive data is screened before training eligibility.

## Phase 8 — Orion Evolution learning pipeline

**Goal:** Reviewed experiences become reproducible training artifacts.

Implement:
- Experience selection and curation.
- Privacy and quality review.
- Dataset builder and supported JSONL formats.
- Immutable dataset versions and provenance.
- Mock trainer connector, then real adapter.
- Training run tracking.
- Held-out evaluation.
- Candidate profile registration.
- User-approved promotion and rollback.

Exit criteria:
- Dataset output validates against the trainer contract.
- Every example traces to approved source experience.
- Candidate evaluation is reproducible.
- Active profile is unchanged until explicit approval.
- Rollback metadata is retained.

## Phase 9 — Voice

**Goal:** Push-to-talk voice through the same command interface.

Implement:
- Global shortcut.
- Microphone capture and privacy state.
- Local STT adapter.
- Local TTS adapter.
- Spoken responses and notifications.
- Interrupt/stop-speaking.
- Quiet hours and voice settings.

Exit criteria:
- Voice request and typed request reach the same agent API.
- Voice provider failure does not break text.
- Mic status is visible.
- User can interrupt speech immediately.

**Implementation status (2026-11-27):** Voice page, mic/privacy state and
availability-checked real STT/TTS boundaries are wired; default providers are
labelled MOCK and no audio engine is installed. Exit criteria requiring a real
voice provider are **not met**.

Wake word, VAD, and continuous conversation are later optional increments.

## Phase 10 — Windows automation

**Goal:** Controlled, auditable Windows operations.

Implement:
- Process execution service.
- PowerShell adapter.
- Approved workspace scopes.
- Argument validation.
- Timeouts and cancellation.
- Output/exit-code capture.
- File-operation controls and recovery.
- Execution audit.

Exit criteria:
- Disallowed targets/paths are blocked.
- Timeout and cancellation tests pass.
- Commands run under defined identity and environment.
- No unrestricted shell is exposed to the model.

**Implementation status (2026-11-28):** execution service and hardened
default-deny facade are implemented; approved roots and executable allowlist
are configurable in `providers.json` but empty by default, so no command runs
until a user configures them explicitly. Automation UI is read-only.

Milestone 7 restricted-execution hardening is complete and verified on
`integration/vertical-slice` (see `MILESTONE_7_SECURITY_REPORT.md`):

- every run passes through the Permission Gateway as a non-idempotent action,
  with the full canonical request (resolved executable + file identity, exact
  arguments, working directory, controlled environment, timeout, output cap)
  bound into the approval hash;
- Windows children are launched suspended, assigned to a kill-on-close Job
  Object, resumed only after assignment, and the job is closed after every run
  so descendants are reaped; containment failure fails closed;
- shells and script launchers are refused even if allowlisted, arguments are
  structured arrays with `shell=False`, the child environment is a fixed
  inherited allowlist plus a deterministic `PATH`, and working directories are
  confined to approved roots;
- `termination_confirmed` reports whether exit was actually observed;
- `tests/unit/test_process_security.py` covers termination, executable
  substitution, argument/shell/env injection, stale approvals and uncertain
  cancellation; full suite: 826 passed, `ruff check .` clean.

Known limitation: an approved general-purpose interpreter can still spawn
arbitrary programs; the allowlist and Job Object constrain the launched process
and its lifecycle, not interpreter behaviour. OS-level isolation (sandbox or
low-privilege account) remains future work.

## Phase 11 — Project Intelligence

**Goal:** Evidence-based project understanding.

Implement:
- Project registry.
- Filesystem/Git read adapters.
- Test command profiles.
- Project briefing.
- Cached knowledge freshness indicators.
- Watchdog foundations.

Exit criteria:
- Branch/status/test claims come from actual inspection.
- Cached knowledge is labelled.
- Git write actions remain gated.
- Project access is scoped.

## Phase 12 — Main-agent delegation

**Goal:** Delegate suitable work to the user's existing main agent.

Implement:
- Replaceable adapter contract.
- Mock adapter.
- Structured task handoff.
- Progress and result retrieval.
- Verification of returned work.
- Permission inheritance.

Exit criteria:
- Delegations are traceable to parent tasks.
- External agent cannot widen Orion permissions.
- Failure and timeout are handled.
- Returned changes are inspected before being treated as complete.

**Implementation status (2026-11-27):** Delegation page and gateway-bound real
provider boundary are wired with an explicit verifier; no external transport is
configured, so the default provider is labelled MOCK and returned work is not
treated as verified. External-agent validation is **not met**.

## Phase 13 — Capability expansion and adaptive workflows

**Goal:** Reusable procedures and bounded ongoing goals.

Implement:
- Procedure registry/versioning.
- User-defined goals and success criteria.
- Scheduling and triggers.
- Daily briefing.
- Quiet Intelligence mode.
- Capability health and diagnostics.
- Improved planning and recovery.

Exit criteria:
- Procedures are inspectable and revocable.
- Goals do not imply unlimited permissions.
- Schedules have budgets, scopes, and stop controls.
- Notifications respect priority and quiet hours.

**Implementation status (2026-11-27):** procedures, goals, triggers, budgets and
authorisation records survive restart in versioned SQLite. The Core starts and
stops a bounded background ticker with its lifecycle; each due trigger is
re-checked by the workflow manager under a per-trigger lock and authorised
through the gateway. Authorisations remain `simulated=True`; no capability is
executed by the ticker. Notification status distinguishes an accepted request
from confirmed display. The default Core has no notification sink configured,
so OS notification display is not validated and is reported unavailable.

## Phase 14 — Gaming and visual interaction

**Goal:** A safe visual-observation/action learning loop.

Implement:
- Selected-window capture.
- Observation processing.
- Action interface.
- Foreground-window and input scope.
- Episode recording.
- Reward/progress evaluation.
- Demonstration and self-attempt datasets.

Exit criteria:
- Input cannot leak to unrelated windows.
- User can interrupt immediately.
- Episodes include observations, actions, and outcomes.
- Game-specific performance is evaluated independently.

**Implementation status (2026-11-27):** Gaming page and selected-window session
boundary are wired; without an injected OS adapter and an explicitly selected
foreground window the page reports UNAVAILABLE. No capture, input or game
performance has been measured. Exit criteria are **not met**.

## Phase 15 — Real hardware and performance validation

**Goal:** Validate real inference and sustained operation on actual hardware.

Implement:
- Supported inference backend(s).
- GTX 980 detection and Maxwell compatibility tests.
- Candidate model benchmarks.
- GTX 1660 training connector validation.
- VRAM/RAM/latency telemetry.
- Sustained operation and recovery tests.

Exit criteria:
- Hardware support is based on measured results.
- Unsupported operations fail clearly.
- Base and adapter load as one profile.
- Performance and stability reports are retained.
- Existing training environment has not been damaged.

**Implementation status (2026-11-27):** Resident AI now reuses `ModelManager`
and the existing model host seam with opt-in Ollama and LM Studio local
OpenAI-compatible endpoints. Conversations persist in Core SQLite, stream over
embedded and authenticated remote Core interfaces, and run on UI workers.
Task creation remains an explicit user action through the existing task and
Permission Gateway pipeline. This provides a local inference integration, not
a measured hardware/runtime validation. Hardware inventory is collected from
the live system; a versioned capability report shows observation-only backend
signal and four explicit `unvalidated` markers in System Monitor. No inference
benchmark, Maxwell compatibility check, VRAM profile, training connector run or
sustained-operation test was performed, and no Python/CUDA environment was
altered. Exit criteria depending on measured results are **not met**; see the
expanded Phase 15 handoff and ADR-015.

## Cross-phase rules

- Tests accompany implementation, not follow it.
- Migrations are versioned and tested.
- Mock and real providers share contracts.
- User-visible state is backed by actual state.
- Security invariants are tested at capability boundaries.
- Keep the active phase small; defer unrelated improvements.
- Update this roadmap when scope changes, with a decision record.

## Phase 16 — Approval-driven capability execution

**Goal:** Make every planned capability action reviewable and require explicit user approval before execution.

Implement:
- Persist task plans in `AWAITING_APPROVAL` with a digest over the objective, user inputs, dependencies and trusted capability metadata.
- Display step parameters, expected outcomes, risk and dependencies in Command Centre.
- Add explicit approve-and-run and reject actions in embedded and remote Core modes.
- Bind Permission Gateway approvals to the exact task, step, resource, scope and arguments; keep them one-time and short-lived.
- Reject stale plans and all execution requests that lack a matching approved digest.
- Preserve the current mock capability boundary; do not claim real filesystem or external capability execution.

Exit criteria:
- New tasks stop at a persisted review state; rejected plans are terminal and have no side effects.
- Editing a plan or changing capability policy invalidates the approval.
- Duplicate approval/run requests cannot execute steps twice.
- Embedded and remote paths show the same parameters and authoritative task states.
- Unit, API and UI tests prove approval, rejection, cancellation and stale-plan behaviour.

**Implementation status (2026-11-27):** complete. New objective submission persists immediately and queues proposal generation on a Core worker. Validated proposals stop in `awaiting_approval`, display inputs/outcomes/dependencies/trusted risk in Command Centre, and support approval or rejection in embedded and remote modes. The approved digest is checked before execution and each step; per-step Permission Gateway approvals are exact, short-lived and one-time. Focused task, API and UI coverage passes; complete suite reports 772 passing tests, Ruff passes, and the offscreen launch smoke passes. Registered handlers remain mock-only; this milestone adds no real side-effect capability.

## Phase 17 — Real read-only filesystem capabilities

**Goal:** Provide a small, useful real capability set without weakening the existing plan review and Permission Gateway boundaries.

Implement:
- Register bounded directory listing, file metadata, UTF-8 text reading and text search operations.
- Restrict access to a dedicated data-directory workspace by default; allow only explicitly configured existing roots otherwise.
- Reject traversal, sensitive path names, symlinks/junctions/reparse points, unsupported/binary files and over-limit operations.
- Require explicit plan review and per-step `files.read` Permission Gateway approval.
- Record redacted execution lifecycle audit; keep file content out of experience records while making bounded results visible to the task owner.
- Expose real task results in embedded and remote Command Centre views.

Exit criteria:
- Path confinement, reparse rejection, bounds, cancellation, approval and audit are covered by regression tests.
- Embedded and remote task result flows return the bounded requested result.
- Isolated temporary-workspace smoke, offscreen UI launch, focused/full tests, repository Ruff and diff checks pass.
- Documentation states the workspace configuration and residual limits; no write/delete/execute capability is introduced.

**Implementation status (2026-11-27):** complete for the stated vertical slice. The four read-only operations are registered in Core with a default isolated workspace and optional configured roots. They reuse Phase 16 review, exact one-time gateway approvals and persisted audit. Capability/config/task/UI focused coverage passed (37 tests), the full suite passed (780 tests), repository Ruff passed, the offscreen Command Centre launch passed, the isolated real-capability smoke completed an approved read with four audit records, and `git diff --check` passed. Content is bounded and common secret formats are redacted, but redaction is heuristic and is not a substitute for reviewing content before sharing it with a model. No write, rename, delete or execute capability was added.

## Phase 18 — Controlled workspace writes

**Goal:** Add narrowly bounded workspace creation and modification while keeping all side effects in the existing approval and Permission Gateway path.

Implement:
- Add create-only text-file, digest-checked text replacement and single-level directory creation.
- Reuse workspace roots, path checks and Windows reparse/final-handle protections.
- Show proposed creation text or unified replacement diff in the plan review UI before approval.
- Bind replacement to the exact target content digest observed during preparation and refuse stale targets.
- Enforce UTF-8 text allowlisting, content/file bounds, exclusive create, atomic replacement where supported and recovery backup retention.
- Audit write outcomes without storing file bodies; keep experience records redacted.
- Carry review preview and structured results over embedded and remote Core task payloads.

Exit criteria:
- Writes cannot begin before plan and exact gateway approvals; modified plans and stale file contents are rejected.
- Creation cannot overwrite; replacement retains a recoverable prior version; directory creation does not recursively create parents.
- Cancellation, duplicate execution, bounds, path confinement, reparse protection, error recovery, audit, UI preview and remote Core are covered by regression tests.
- Focused/full tests, repository Ruff, offscreen UI launch, Command Centre review smoke, isolated real-write smoke and diff checks pass.
- No delete, rename, arbitrary patch, shell, or unrestricted launch capability is introduced.

**Implementation status (2026-11-27):** complete for the stated vertical slice. The three write capabilities and plan-bound previews/digests are wired through Phase 16 approval and embedded/remote Core task views. Focused cross-layer tests passed (55); the full suite passed (790); repository Ruff and compile checks passed; offscreen Command Centre launch and Qt review-preview coverage passed; the isolated real-write smoke created, replaced and created a directory through separately reviewed tasks and verified the recovery backup; `git diff --check` passed. Windows replacement uses `ReplaceFileW` to preserve the prior file atomically. In-process replacements serialize; a narrow race with a separate OS process between the final digest check and replacement remains documented in ADR-019.

## Roadmap reconciliation (2026-12-01)

**Phase count correction:** the roadmap contains **19 phases, numbered 0–18**, not
17. Phase 0 is the architecture baseline (documentation only). Phases 16–18 were
appended after the original 0–15 set, which is why transitional reports cited a
smaller denominator. "9/17" figures in earlier reports are superseded by the
evidence-based status below; completion percentages must use 19 as the
denominator, or 18 if the documentation-only Phase 0 is excluded.

**Evidence-based status categories** (a class, protocol, schema or UI placeholder
does not by itself constitute completion):

- Fully implemented and tested: **Phases 0, 1, 3, 4, 5, 6, 10, 12 (contract),
  13, 16, 17, 18** — 12 phases. (Phase 12's provider/manager/verifier and its
  gateway contract are implemented and unit-tested; only a *real external
  transport* is absent.)
- Implemented and unit-tested, not runtime-validated: **Phases 7, 8, 11** —
  durable experience capture, learning pipeline and project intelligence exist
  with tests but no broader platform validation.
- Implemented but awaiting real infrastructure: **Phase 9** (voice providers are
  real adapters with injected callables; Whisper and pyttsx3 are installed; no
  persistent microphone/audio engine is wired), **Phase 14** (`RealWindowSession`
  + `WindowOSAdapter` protocol are implemented and unit-tested; no live selected-
  window capture adapter is configured), **Phase 15** (see below).
- Hardware-validated (partial): **Phase 15** — the GTX 1660 was genuinely
  identified and benchmarked through Ollama on 2026-12-01 (one 48-token,
  1-warm-up/3-measured-run workload; ~31 tokens/s, 5660 MiB peak VRAM, 89 %
  peak GPU utilisation, 59 °C, 75 W). See `PHASE15_GTX1660_VALIDATION.md`.
  Long-duration stability, peak RAM, training connector and GTX 980 Maxwell
  compatibility remain **unvalidated**; those fields stay `unvalidated` in the
  capability report because that report is observation-only.

No phase is claimed complete merely because a UI or protocol exists. External
transport (Phase 12) and a configured OS adapter (Phase 14) remain genuine
external-infrastructure dependencies for their *live* exit criteria.

**Operational maturation (2026-12-01, second pass):**

- Evidence-based verification: capabilities may declare an `output_schema`;
  the executor now validates real handler output against it and refuses to
  report a malformed result as verified success. The default verifier records
  concrete evidence and explicitly distinguishes `verified`, `verified_partial`
  and "verification unavailable (no declared output contracts)". The seven
  real filesystem capabilities declare output contracts.
- Phase 14: a **concrete** `WindowsWindowAdapter` now implements
  `WindowOSAdapter` with win32gui/mss (selected-window rect only, foreground
  re-check, hidden/minimized/vanished handling, key release on cancel, `mss`
  context cleanup). It is injectable and tested with fake Windows modules,
  including an end-to-end run through `RealWindowSession`. It is still not
  claimed as live-runtime validated against a real game.
- Phase 12: a **concrete** `LocalDelegationTransport` implements the transport
  contract with an in-process bounded, cancellable task lifecycle, request and
  artifact validation, inherited-permission default-deny, duplicate-submit
  idempotency, timeout honesty and an audit trail. It is not a network service
  and never widens the PermissionGateway's authority.
- Voice remains genuinely blocked on an audio-capture library (`sounddevice` /
  `pyaudio` are not installed) and a physical microphone; no large model or
  unnecessary dependency was installed.


## Resident intelligence completion follow-up

The additional model-routing, local semantic-embedding and resource-forecasting
work is tracked separately so the original phase history and acceptance records
remain intact. See
[RESIDENT_INTELLIGENCE_COMPLETION.md](RESIDENT_INTELLIGENCE_COMPLETION.md)
for implemented library primitives, application-wiring gaps and outstanding
hardware/integration acceptance work.
