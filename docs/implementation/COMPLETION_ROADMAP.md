# Orion Completion Roadmap

This roadmap completes Orion from its current foundation-complete state to a
fully functional, validated personal AI workstation. It assumes the current
`integration/vertical-slice` baseline: durable task/memory/experience/permission
state, approval-driven capability execution, real filesystem capabilities,
controlled workspace writes, real local inference via Ollama, and an honest UI.

## Guiding rules

- Do not claim a capability is operational until it is configured and measured.
- Keep mock, unavailable, degraded, and operational states explicit.
- Preserve the known-working GTX 1660 environment.
- Do not alter user data or credentials without explicit approval.
- Run tests and update docs after every phase.

## Phase K — Integration and reconciliation (new first phase)

Goal: Close the integration gap between existing subsystems before adding further capabilities.

Tasks:
- Inventory all services, providers, capabilities, UI entry points, background workers and persistence paths; classify each as REAL, MOCK, UNAVAILABLE or UNVALIDATED using runtime evidence.
- Trace complete user-facing flows across Core, Resident Agent, task manager, planner, gateway, executor, verification, experience capture, memory and UI.
- Identify duplicate implementations, unreachable code, disconnected pages/actions, incompatible contracts, hard-coded simulated state, and unhandled provider failure paths.
- Establish integration tests for objective intake → plan review → approval → execution → verification → result/experience persistence → restart/resume.
- Verify embedded and remote Core behaviour parity where supported; explicitly document exceptions.
- Reconcile phase reports, README claims and roadmap status against the current source and executed evidence.
- Preserve current architectural decisions and user modifications; no unrelated project changes.

Exit criteria:
- Evidence-backed subsystem inventory and findings report.
- Highest-priority cross-layer defects repaired with regression coverage.
- Full suite, lint, compile and launch checks run and reported honestly.
- All unresolved findings have severity, rationale, owner/workstream and acceptance criteria.

## Phase L — Objective verification, cancellation and recovery

Goal: Make completion, cancellation, uncertainty and recovery trustworthy across the durable task lifecycle.

Tasks:
- Audit state transitions and terminal-state invariants across executor, agent, task manager, Core/API and UI.
- Prevent cancellation or other terminal states being overwritten by final verification or late worker results.
- Make verification outcomes explicit: VERIFIED, PARTIAL, FAILED, UNCERTAIN or RECOVERY_REQUIRED, with evidence and unmet criteria.
- Ensure verification does not imply success from exit codes, HTTP status or model assertions alone.
- Reconcile crash recovery with non-idempotent step history; quarantine uncertain actions instead of replaying blindly.
- Test concurrent run/cancel/review requests, shutdown, restart and late completion.
- Expose task progress, steps, result, verification status and cancellation state consistently in the UI.

Exit criteria:
- Terminal states are not overwritten by late work.
- Cancellation and uncertain outcomes are accurately persisted.
- Recovery never blindly replays a side-effecting action.
- Regression and integration tests cover terminal-state races, restart and recovery.

## Phase M — Real bounded scheduler workflow

Goal: Validate one end-to-end scheduled workflow without weakening permissions or budgets.

Tasks:
- Audit due calculation, UTC/time-zone normalization, quiet hours, budget accounting, trigger locks and ticker shutdown/restart.
- Repair concurrency and atomicity defects found by tests.
- Ensure linked procedure/goal enablement, approval and stop/revoke state are rechecked at firing time.
- Connect a real notification sink only when configured; otherwise report notification unavailable, not delivered.
- Start with a safe read-only or explicitly reviewed workflow and keep the scheduler fail-closed.
- Verify due trigger → policy/budget checks → task creation/approved execution path → outcome verification → persistence → notification, without bypassing plan review or the Permission Gateway.
- Add focused scheduler tests and restart/duplicate-trigger integration tests.

Exit criteria:
- A safe bounded workflow is exercised end-to-end with evidence.
- Trigger concurrency, quiet hours, budget, cancellation, stop and restart tests pass.
- Notifications are reported as delivered only when confirmed.

## Phase N — Operations Centre integration

Goal: Make the Command Centre a coherent, actionable view of authoritative Core state.

Tasks:
- Audit navigation, implemented pages, empty/loading/error/degraded states and refresh behaviour.
- Ensure the Command Centre displays objectives, tasks, progress, review/approval state, results, verification, failures, uncertainty, cancellation and active schedules.
- Add actionable controls only where supported by the real service/API and Permission Gateway.
- Ensure background execution remains Core-owned and the UI is reconnectable.
- Reconcile embedded and remote mode presentation and service availability.

Exit criteria:
- Command Centre controls operate against authoritative state, not local simulation.
- UI can reconnect and refresh without losing or duplicating work.
- Relevant Qt tests and offscreen launch checks pass.

## Phase O — Security and integration regression audit

Goal: Re-test security invariants across all real cross-component paths.

Tasks:
- Test approval binding, stale plan invalidation, policy revocation, one-time use, concurrent requests and fail-closed behaviour.
- Test filesystem, process, remote Core, memory/experience privacy, model/file prompt injection and logging boundaries.
- Test scheduler and delegation privilege inheritance, failure, timeouts and uncertain outcomes.
- Review residual Windows process and filesystem races and document mitigations/limits.
- Add cross-layer tests for identified defects; avoid introducing parallel permission or executor mechanisms.

Exit criteria:
- Findings are documented and prioritized.
- Critical/high findings are fixed or explicitly blocked with justification.
- Security regression suite passes.
- Residual risks are accurately documented.

## Implementation ordering

Phases K–O are a gate before proceeding with feature-completion phases A–J. Work must be evidence-led and incremental. These phases do not authorize unsafe execution, unrestricted shell access, automatic permission expansion, training promotion, external delegation or hardware/environment changes. User-controlled configuration and hardware/provider decisions remain explicit.

## Phase A — Resident real-model operation

Goal: Orion uses a validated real model by default for planning and chat.

Tasks:
- Select resident model profile (`qwen2.5-coder:3b` recommended for 4 GiB).
- Add provider configuration and startup loading for the real model host.
- Wire `ModelPlanner` as the planner when a real model is ready.
- Validate plan generation, tool selection, and task execution with the real model.
- Add model health, timeout, cancellation, and recovery handling.
- Update README and UI to show configured model status.

Exit criteria:
- Core starts READY with a real non-mock model.
- Resident AI chat and model-driven task planning work.
- Model failure degrades gracefully and is honestly reported.

## Phase B — Voice

Goal: Push-to-talk voice works through the same command interface as text.

Tasks:
- Implement real STT and TTS adapters.
- Add microphone capture and privacy state.
- Add global shortcut and interrupt/stop-speaking.
- Route voice requests through the same agent API.
- Handle voice provider failure without breaking text.

Exit criteria:
- Voice request and typed request reach the same agent API.
- Voice provider failure does not break text.
- Mic status is visible.
- User can interrupt speech immediately.

## Phase C — Delegation

Goal: Orion can delegate suitable work to an external main agent.

Tasks:
- Implement a real external transport adapter.
- Add structured task handoff.
- Add progress and result retrieval.
- Verify returned work before treating it complete.
- Enforce permission inheritance.

Exit criteria:
- Delegations are traceable to parent tasks.
- External agent cannot widen Orion permissions.
- Failure and timeout are handled.
- Returned changes are inspected before completion.

## Phase D — Gaming and visual interaction

Goal: A safe visual-observation/action learning loop.

Tasks:
- Implement selected-window capture.
- Add observation processing and action interface.
- Enforce foreground-window and input scope.
- Add episode recording with observations, actions, outcomes.
- Add reward/progress evaluation.

Exit criteria:
- Input cannot leak to unrelated windows.
- User can interrupt immediately.
- Episodes include observations, actions, and outcomes.
- Game-specific performance is evaluated independently.

## Phase E — Hardware and performance validation

Goal: Measured, documented support for real hardware.

Tasks:
- Validate GTX 980 Maxwell compatibility when installed.
- Measure VRAM profiles, latency, throughput, and OOM behaviour.
- Run sustained operation and recovery tests.
- Validate GTX 1660 training connector.
- Document all measured results.

Exit criteria:
- Hardware support is based on measured results.
- Unsupported operations fail clearly.
- Base and adapter load as one profile.
- Performance and stability reports are retained.
- Existing training environment is not damaged.

## Phase F — Learning pipeline completion

Goal: Reviewed experiences become reproducible training artifacts using a real trainer.

Tasks:
- Connect `RealTrainerConnector` to a real trainer.
- Validate held-out evaluation.
- Perform candidate evaluation and user-approved promotion.
- Add rollback validation.
- Document trainer contract and results.

Exit criteria:
- Dataset output validates against trainer contract.
- Every example traces to approved source experience.
- Candidate evaluation is reproducible.
- Active profile unchanged until explicit approval.
- Rollback metadata retained.

## Phase G — Automation and security completion

Goal: Controlled, auditable Windows operations with user-owned policy.

Tasks:
- Configure and validate approved roots and executable allowlist.
- Add OS-level isolation if required.
- Validate timeout, cancellation, and containment.
- Keep default-deny behaviour.

Exit criteria:
- Disallowed targets/paths are blocked.
- Timeout and cancellation tests pass.
- Commands run under defined identity and environment.
- No unrestricted shell is exposed to the model.

## Phase H — Memory and UI completion

Goal: User-controllable memory and a clear operational UI.

Tasks:
- Make scope exclusion editable.
- Expose restore safely or document why it remains hidden.
- Add capability matrix (`REAL`, `MOCK`, `UNAVAILABLE`, `UNVALIDATED`).
- Add provider diagnostics.
- Show configured resident model and last health result.

Exit criteria:
- Memory scope and provenance are visible and controllable.
- Excluded/deleted items are not returned.
- Restore is tested or deliberately unavailable.
- Sensitive data excluded from ordinary logs.

## Phase I — Infrastructure completion

Goal: Production-grade local service behaviour.

Tasks:
- Implement Windows Credential Manager integration.
- Add push event stream.
- Keep poll-based resync as fallback.
- Validate standalone Core lifecycle and recovery.

Exit criteria:
- Credential storage is OS-protected.
- Event stream is reliable and resync-safe.
- Core remains resident and recoverable.

## Phase J — Final acceptance

Goal: All roadmap exit criteria are met.

Tasks:
- Run full test suite.
- Run Ruff and type checks.
- Run real-provider and hardware validation.
- Update documentation and ADRs.
- Produce final completion report.

Exit criteria:
- Orion starts with Windows and remains resident.
- It loads a validated model.
- It accepts objectives and executes approved tasks.
- It remembers experiences and learns from approved examples.
- It safely continues without manual subsystem management.
- No mock state is presented as operational.

## User decisions required

- Resident model profile.
- Automation roots and executable allowlist.
- Delegation transport and scope.
- Selected game window and adapter.
- Hardware test plan for GTX 980 and sustained operation.
- Whether to expose memory restore in the UI.
