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
- Add model health, timeout, cancellation, and recovery handling. (done: bounded request timeout, cancellation, typed OOM/disconnect classification, connection probing and bounded `recover()` in the local OpenAI-compatible host; `ModelManager.display_state` publishes ready/busy/unavailable/failed/recovering honestly. Covered by deterministic unit tests; live GPU OOM and server-restart validation remain outstanding.)
- Update README and UI to show configured model status. (done: capability matrix reports the loaded profile)

Exit criteria:
- Core starts READY with a real non-mock model.
- Resident AI chat and model-driven task planning work.
- Model failure degrades gracefully and is honestly reported.

## Phase B — Voice

Goal: Push-to-talk voice works through the same command interface as text.

Tasks:
- Implement real STT and TTS adapters. (done: faster-whisper/CTranslate2 STT and pyttsx3/SAPI TTS; live evidence in `docs/operations/VOICE_RUNTIME.md`)
- Add microphone capture and privacy state. (partial: privacy state and the bounded in-memory capture state machine exist; `SoundDeviceMicCapture` enumerates and selects input devices by index/name or `ORION_MIC_DEVICE`, records device-loss errors and can reopen the stream. This workstation has no input device, so live microphone capture remains unvalidated.)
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
- Implement selected-window capture. (software done: concrete `WindowsWindowAdapter` and `RealWindowSession`; live game validation outstanding)
- Add observation processing and action interface. (done: observation/action models plus a bounded selected-window session)
- Enforce foreground-window and input scope. (done: the foreground window is rechecked before every observation and action; unit-tested with fakes)
- Add episode recording with observations, actions, outcomes. (done: the manager records observations/actions per episode and converts a finished episode to a structured, non-training `Experience`; see `GamingEpisode.as_experience`)
- Add reward/progress evaluation. (partial: reward and explicit success metrics are recorded, but there is no automatic game-specific progress evaluation)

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


## Current evidence snapshot (2026-12-11)

This section supersedes older status statements above where later validation
has changed the evidence. It does not waive the exit criteria of any phase.

### Confirmed since the earlier phase notes

- Resident model: a real OpenAI-compatible local host and `ModelPlanner` are
  wired. Live chat and planning were validated with `qwen2.5-coder:3b` on the
  GTX 1660 (see `MODEL_RUNTIME_VALIDATION.md`). A separate live check validated
  Core READY, chat and model-driven planning through llama.cpp on the GTX 980
  (see `GTX980_MAXWELL_VALIDATION.md`). Approved task execution remains
  permission-gated. Model failure/recovery and broader prompt-quality testing
  remain acceptance work.
- Voice: real STT/TTS adapters, a Win32 global push-to-talk hotkey, VAD
  endpointing, TTS chunking and barge-in are implemented. The current workstation
  has no microphone input device and no live capture source is attached to
  `VoiceManager`; live microphone capture is therefore not validated. CPU STT
  works; CTranslate2 CUDA fails on the GTX 980.
- Delegation: `LocalDelegationTransport` is an in-process local transport, not
  an external network/main-agent transport. Structured handoff, progress,
  verification and fail-closed permission boundaries are implemented.
- Gaming: a concrete selected-window adapter exists and is unit-tested. Episodes
  record observations and actions and convert to structured, non-training
  experience records with an honest outcome; there is no complete live
  visual-action/game-learning loop or real-game validation.
- Hardware: the GTX 980 has a measured, sustained 207-second
  `qwen2.5-coder:3b` Q4_K_M llama.cpp CUDA run at about 39.5 tokens/s, with
  about 2.77 GB peak VRAM and 78 °C peak temperature. This is backend- and
  model-specific. Ollama GPU pinning to the 980 is unreliable, and CTranslate2
  CUDA STT does not work on it. The GTX 1660 remains faster in the same model
  test. No VRAM pooling is possible.
- Automation: the scoped default-deny path has been smoke-tested. Windows Job
  Objects provide process-tree lifetime containment in the hardened process
  runner, but a restricted token/AppContainer or equivalent low-privilege OS
  sandbox has not been validated.
- Memory: hybrid FTS5 + deterministic local hashed n-gram retrieval and
  consolidation are implemented. The recorded labelled test improved recall@3
  from 0.75 to 1.0 (precision@3 0.25 to 0.33); this is lexical-fuzzy retrieval,
  not model-backed semantic embeddings. Confidence decay is implemented
  (`MemoryManager.decay_confidence`: a configurable half-life toward a floor,
  skipping pinned, secret, superseded, excluded and expired records;
  verification resets the clock).
- Engineering hygiene: the Windows CI workflow runs Ruff, documentation-link
  checks, the full pytest suite and an offscreen smoke launch. The previous CI
  run failed on two environment-dependent tests: `create_stt_provider` allowed
  its availability probe to override a missing STT module, and an injected
  gaming OS adapter was still gated on `mss`/`win32gui` being installed. Both
  were real availability-reporting defects and are fixed at the source (not by
  skipping tests); the full suite passes locally. A fresh CI run is still
  required before this gate is marked green.

### Remaining acceptance work

1. **Resident operation:** test startup, cold/warm model load, health loss,
   timeout, cancellation, server restart and recovery across the selected
   profile; add a small prompt/plan regression set and retain the actual model,
   backend, device, context and results. Failure classification, disconnect
   detection and bounded recovery are now unit-tested; live health-loss and
   restart evidence is still required.
2. **Voice:** attach and validate a real microphone capture backend on a device
   with a working input source; verify privacy pause, global hotkey, VAD,
   transcript confidence and barge-in end to end. Do not claim live microphone
   input on a machine with no input device.
3. **Delegation:** implement and test the explicitly selected external transport
   and endpoint. Until then, label the in-process transport accurately.
4. **Gaming:** complete selected-window observation/action wiring, foreground
   input containment, interrupt, episode recording and outcome evaluation; test
   on a user-selected game window.
5. **Learning:** connect `RealTrainerConnector` to an actual trainer without
   modifying another project or its environment; run held-out evaluation,
   candidate promotion approval and rollback tests.
6. **Security:** decide whether the product requires restricted-token or
   AppContainer isolation beyond the existing Job Object process-tree
   containment. Do not treat a Job Object alone as a security sandbox.
7. **Final acceptance:** run the entire suite and all configured quality gates
   from a clean Windows checkout, then complete real-provider/hardware tests and
   publish a final evidence-backed acceptance report.

### Inputs that cannot safely be invented by an implementation agent

- Which external delegation service/transport and endpoint Orion should use.
- Which game/window should be targeted for live visual interaction.
- Which real trainer command, endpoint, model and dataset contract should be
  used for training validation.
- Which microphone/audio device should be treated as the live capture source.
- Whether to enable a stronger OS isolation boundary and what capabilities it
  must permit.
- The final resident model profile and its operational budget if the user
  wants a profile different from the currently validated Qwen 2.5 Coder 3B
  configuration.

These are product/environment decisions, not missing code that can be safely
filled with guessed defaults.
