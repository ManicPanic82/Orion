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

## Phase A — Resident real-model operation

Goal: Orion uses a validated real model by default for planning and chat.

Tasks:
- Select resident model profile (`qwen2.5-coder:3b` recommended for 4 GiB). (done: selected and loaded)
- Add provider configuration and startup loading for the real model host. (done: `build_default_services` + `OrionCore.start`, ADR/provider doc)
- Wire `ModelPlanner` as the planner when a real model is ready. (done)
- Validate plan generation, tool selection, and task execution with the real model. (done: chat and plan generation validated live; execution remains approval-gated, `docs/implementation/MODEL_RUNTIME_VALIDATION.md`)
- Add model health, timeout, cancellation, and recovery handling.
- Update README and UI to show configured model status. (done: capability matrix reports the loaded profile)

Exit criteria:
- Core starts READY with a real non-mock model.
- Resident AI chat and model-driven task planning work.
- Model failure degrades gracefully and is honestly reported.

## Phase B — Voice

Goal: Push-to-talk voice works through the same command interface as text.

Tasks:
- Implement real STT and TTS adapters. (done: faster-whisper/CTranslate2 STT and pyttsx3/SAPI TTS; live evidence in `docs/operations/VOICE_RUNTIME.md`)
- Add microphone capture and privacy state. (partial: privacy state and the bounded in-memory capture state machine exist; this workstation has no input device, so no live microphone source is attached)
- Add global shortcut and interrupt/stop-speaking. (done: in-app window shortcuts Ctrl+Shift+M / Ctrl+Shift+T plus Voice page buttons; not an OS-wide hotkey; TTS interrupt live-validated at 0.5 s)
- Route voice requests through the same agent API. (done: `voice_manager.message_callback` accepts an objective)
- Handle voice provider failure without breaking text. (done: fail-closed providers and unit coverage)

Exit criteria:
- Voice request and typed request reach the same agent API.
- Voice provider failure does not break text.
- Mic status is visible.
- User can interrupt speech immediately.

## Phase C — Delegation

Goal: Orion can delegate suitable work to an external main agent.

Tasks:
- Implement a real external transport adapter. (done: local model transport in `LocalDelegationTransport`; external endpoint remains injectable, `docs/implementation/DELEGATION_RUNTIME_VALIDATION.md`)
- Add structured task handoff. (done: `DelegationHandoff`, caller permission context deliberately not forwarded)
- Add progress and result retrieval. (done: non-blocking `submit` + authoritative `progress`; live check completed in 0.54 s)
- Verify returned work before treating it complete. (done: explicit verifier; default requires completed + artifacts)
- Enforce permission inheritance. (done: gateway-bound, per-operation grant, fail closed)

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
- Configure and validate approved roots and executable allowlist. (done: scoped sandbox validated 2026-12-04, `docs/operations/AUTOMATION_RUNTIME.md`)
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
- Make scope exclusion editable. (done: Memory page controls; persisted safely)
- Expose restore safely or document why it remains hidden. (done: documented in `docs/operations/MEMORY_RESTORE.md`)
- Add capability matrix (`REAL`, `MOCK`, `UNAVAILABLE`, `UNVALIDATED`). (done: System Monitor capability matrix)
- Add provider diagnostics. (done: System Monitor capability matrix)
- Show configured resident model and last health result.

Exit criteria:
- Memory scope and provenance are visible and controllable.
- Excluded/deleted items are not returned.
- Restore is tested or deliberately unavailable.
- Sensitive data excluded from ordinary logs.

## Phase I — Infrastructure completion

Goal: Production-grade local service behaviour.

Tasks:
- Implement Windows Credential Manager integration. (done: preferred for new Core tokens, ADR-021)
- Add push event stream. (done: embedded Core push and remote SSE, ADR-020)
- Keep poll-based resync as fallback. (done: bounded 2 s fallback only when no push)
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
