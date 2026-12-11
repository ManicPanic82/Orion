# Orion Phase 16 — Implementation Map

## Verified Baseline
- 880/880 tests passing, Ruff clean
- Branch: integration/vertical-slice
- 12 fully implemented UI tabs
- Voice TTS operational (pyttsx3/SAPI)
- Known blockers: STT (audio capture), external delegation transport, gaming capture validation, GTX 980

## Service Architecture Map

### Core Services (from build_default_services)

| Service | Type | Key Characteristics |
|---------|------|---------------------|
| `voice_manager` | VoiceManager | STT/TTS boundary; duck-typed; real providers via pyttsx3; mock defaults |
| `task_manager` | TaskManager | Objective/task lifecycle; approval enforcement; persistence (SQLite) |
| `permission_gateway` | PermissionGateway | AutonomyMode.SUPERVISED; default-deny; single-use approvals; auditable |
| `delegation_manager` | DelegationManager | RealDelegationProvider + injected transport; permission-bound handoffs |
| `model_manager` | ModelManager | RealLocalModelHost lifecycle; probe/load/generate/unload; cancellation |
| `workflow_manager` | WorkflowManager | Permission-gated workflow execution; scheduler integration |
| `scheduler` | Scheduler | Trigger ticker over WorkflowManager; authorises due triggers through gateway |
| `learning_manager` | LearningManager | Experience review, evaluation, promotion, persistence |

### Key Cross-Service Dependencies

1. **Task → PermissionGateway** Every task execution passes through the gateway (single-use approvals, default-deny)
2. **Scheduler → WorkflowManager → PermissionGateway** Triggers fire through the same gateway
3. **DelegationManager → PermissionGateway + RealDelegationProvider** Handoffs are permission-bound
4. **ModelManager → PermissionGateway** Model load/generate respects autonomy settings
5. **VoiceManager → No direct gateway** (uses mock defaults; TTS speak passes through gateway if configured)

### Data Stores (all SQLite, all within temp db per test)

| Store | Tables | Key Fields |
|-------|--------|------------|
| Task store | tasks, task_approvals, task_events | task_id, state, plan_hash, autonomy, permission_context |
| Project store | projects, project_objectives | project_id, name, status, objectives |
| Memory store | memories, memory_feedback | id, content, source, verified, provenance |
| Experience store | experiences, experience_feedback | id, procedure_id, outcome, lessons |
| Workflow store | workflows, workflow_decisions | id, status, decisions, audit |
| Automation store | automation_config, automation_audit | config_id, roots, allowed, decisions |

### Existing Infrastructure (already implemented)

- **Objective/Task lifecycle:** 12/12 objectives completed; persistence across restart; cancellation; concurrency
- **Approval mechanism:** Single-use; 6-way race → 1 allow/5 deny; default-deny binding mismatch; auditable
- **Core restart:** server_close() fix; is_closed guard; fresh server on restart; 5 cycles verified
- **UI tabs:** 12/12 implemented with NavDestination metadata (implemented flag)
- **Voice TTS:** pyttsx3/SAPI; RealTTSProvider health_check fix (this session)
- **Delegation:** In-process transport; permission-bound handoffs; 28 boundary tests pass
- **Filesystem:** 9 capabilities with output schemas; content redaction
- **Learning/experience:** Auto Learn pipeline; evaluation-based promotion; persistence
- **Model hosting:** RealLocalModelHost with probe/load/generate/unload; cancellation support
- **Scheduler:** Trigger ticker; authorises due triggers through permission gateway

### UI → Service Mapping (15 tabs)

| Tab | Service | State Source |
|-----|---------|--------------|
| Command Centre | task_manager + permission_gateway | live task counts, approval queue, operational status |
| Resident AI | voice_manager + model_manager | TTS status, agent availability, autonomy level |
| Agent Activity | task_manager | live tasks, steps, execution history, failures |
| Approvals | permission_gateway | pending grants, audit, risk classification |
| Projects | project_store | project status, linked objectives, blockers |
| Automation | automation config + scheduler | scheduled work, triggers, budgets |
| Workflows | workflow_manager + scheduler | procedure execution, budgets, review state |
| Experience & Learning | learning_manager | experience records, evaluation outcomes |
| Model Manager | model_manager + permission_gateway | model profiles, runtime state, health |
| System Monitor | all services | provider availability, worker count, resource use |
| Settings | all config stores | autonomy level, quiet hours, limits, preferences |
| Command Centre (detail) | task_manager + model_manager | objective progress, evidence, next actions |
| Memory | memory_store | stored facts, provenance, control |
| Delegation | delegation_manager + permission_gateway | handoff status, verification, audit |

### Critical Constraints (from mission rules)

1. **No destructive Git operations** — no reset, clean, stash, commit, push, branch switch
2. **Preserve all existing modifications** — 11 files already modified from shakeout
3. **No test weakening** — cannot skip, skip, or weaken assertions
4. **No external infrastructure** unless genuinely required — STT/audio, GTX 980, live game window, external delegation transport
5. **Keep changes small, cohesive, reversible**
6. **All new code test-first** with regression tests
7. **Security boundaries** — default-deny, single-use approvals, gateway every side effect

### What Already Works (no new infrastructure needed)

- Objective/task create, edit, pause, resume, cancel
- Priority assignment and deadline tracking
- Autonomy level persistence (Supervised mode)
- Single-use approval enforcement
- Core restart persistence
- Task persistence across restart
- 50-cycle stability (threads stable, memory growth ~309 KiB)
- 5 start/stop restart cycles
- 12-task cycle with approval handling
- Cancellation confirmed working
- Concurrent permission decisions (8-thread race)
- Delegation concurrent submits (10 unique IDs)
- Evidence-based capability verification
- 90 Qt tests passing
- Ruff clean

### Integration Opportunities (Phase 16 focus areas)

1. **Command Centre operational overview** — pull live data from task_manager, permission_gateway, model_manager
2. **Autonomy policy** — persistent configuration, safe defaults, explicit level changes, audit records
3. **Proactive planning** — scheduler-driven: daily review, overdue tasks, blocked objectives, next actions
4. **Stall detection** — use real timestamps, state transitions, execution evidence
5. **Recovery** — bounded retry, provider reinit, task reconciliation, failure summary
6. **Project-aware context** — when working on objective, retrieve relevant project info
7. **Memory integrity** — distinguish user facts, retrieved info, agent suggestions, verified results
8. **Experience recording** — capture what was attempted, capability used, success, verification outcome
9. **Agent interaction** — manage objective from beginning to end using real agent infrastructure
10. **UI consistency** — ensure all 15 tabs have real functionality, not mock

### Blockers (external infrastructure, NOT to be solved unless required)

1. **STT** — `sounddevice`/`pyaudio` + microphone (Phase 9)
2. **External delegation transport** — callable for cross-process agent communication (Phase 12)
3. **Gaming capture** — real game window validation (Phase 14)
4. **GTX 980/sustained GPU** — long-duration benchmark (Phase 15)

These must not distract from Phase 16 unless a specific implementation requirement genuinely depends on them.