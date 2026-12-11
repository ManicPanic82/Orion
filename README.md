# Orion

**An intelligence that evolves.**

Orion is a local-first, persistent personal AI workstation: one integrated assistant that accepts objectives, plans and performs permitted work, uses modular capabilities, remembers useful context, learns from reviewed experience, and improves through evaluated model updates.

This repository is the source of truth for Orion's product vision, architecture, engineering rules, subsystem contracts, implementation roadmap, and operational guidance.

## Project status

**Stage:** Phases 1–18 have implementation foundations, plus improvement-roadmap slices R1 (startup), R3 (capability contracts and permission UX), R4 (web hardening), R5 (chat↔task loop) and R7 (memory quality); real filesystem and web access are policy-scoped and approval-driven, while inference and hardware acceptance validation remain outstanding
**Application implementation:** Core pipeline, durable stores, permission gateway and all Operations Centre pages are wired; external runtimes remain explicitly unconfigured/unvalidated
**Platform target:** Windows 10/11 x64, with Windows 10 compatibility treated as an explicit constraint  
**Desktop UI:** PySide6  
**Persistent store:** SQLite, with migrations  
**Initial development strategy:** Mock-first, incremental, test-driven  
**Primary interaction:** Text, followed by push-to-talk voice  
**Agent design:** One integrated resident assistant with modular capabilities

Do not interpret planned functionality as implemented functionality. UI and diagnostics must distinguish mock, unavailable, degraded, and operational states.

Current honesty boundary: the objective/task/permission pipeline is real and durable (tasks, memories, experiences, grants, approvals and audit survive restart). Reviewed filesystem tasks can list, inspect, read and search bounded content, create text files without overwriting, replace reviewed text files only when their content digest is unchanged, and create one directory beneath an existing workspace parent. Filesystem access defaults to `<data-dir>/workspace`; every write requires plan review and exact Permission Gateway approval. Replacements retain a recovery copy. Planning defaults to the deterministic rule-based planner unless a model-driven planner is configured. Real local inference has now been validated on a GTX 1660 through Ollama (`tinyllama:latest`) via `OpenAICompatibleLocalModelHost`; see `docs/implementation/PHASE_15_VALIDATION_REPORT.md`. A model-driven planner, held-out evaluator, delegated main-agent transport and selected-window gaming session remain available behind injected contracts and are not yet validated; the real trainer connector can drive the installed Unsloth CLI when `ORION_UNSLOTH_MODEL` is set (see `docs/implementation/UNSLOTH_TRAINER.md`). Voice STT/TTS run locally (faster-whisper, Kokoro neural TTS with a SAPI fallback); live microphone capture still depends on a working input device, which this workstation does not expose. Resident AI chat can perform web research and run read-only or side-effecting tasks only after explicit confirmation, through the same executor and Permission Gateway as the task pipeline; web targets are SSRF-guarded with per-hop IP pinning and optional domain policy. Memory retrieval is hybrid (FTS5 BM25 fused with deterministic local embeddings) with duplicate consolidation. Voice and Delegation pages report `MOCK` only when a labelled mock provider is actually injected (the default composition uses real local providers), Gaming reports `UNAVAILABLE` until a game window is selected, and System Monitor marks GTX 980 Maxwell, GTX 1660 training, benchmarks and sustained operation as `unvalidated`. Standalone Core protects its loopback token with user-scoped Windows DPAPI where available and states the actual mode when plaintext fallback is used; its event archive is notification history only. See [ADR-012](docs/decisions/ADR-012-opt-in-provider-configuration.md)–[ADR-019](docs/decisions/ADR-019-controlled-workspace-writes.md).

## Start here

Read these documents in order before changing the architecture or implementing a subsystem:

1. [VISION.md](VISION.md) — product intent, principles, scope, and non-goals.
2. [ARCHITECTURE.md](ARCHITECTURE.md) — system boundaries, runtime topology, and major data flows.
3. [AGENTS.md](AGENTS.md) — mandatory instructions for every coding agent.
4. [Implementation roadmap](docs/implementation/ROADMAP.md) — phases, dependencies, and exit criteria.
5. [Architecture decisions](docs/decisions/README.md) — decisions and their rationale.
6. [Subsystem guides](docs/agent-guides/README.md) — implementation instructions for individual components.

## Running Orion Workstation (Phase 1)

Verified on Windows 11 x64 with Python 3.12.10 and PySide6 6.12.0.

```powershell
Set-Location <OrionRepository>
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m orion
```

Lifecycle behaviour:

- Closing the window minimises Orion to the notification area; the process keeps running (ADR-009).
- Quit from the tray menu, or press `Ctrl+Q` while the window is open.
- Launching Orion again raises the existing window instead of opening a duplicate, so a
  hidden window is always recoverable.
- `--minimised` starts with no visible window; this is what the login entry uses.
- Login autostart is offered once, with *Yes* pre-selected, and can be changed in Settings (ADR-010).

Checks:

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe scripts\smoke_launch.py
```

Mutable state lives under `%APPDATA%\Orion`: versioned `settings.json` for UI
preferences, opt-in `providers.json` descriptors, the authoritative `orion.db`
SQLite store, and (for standalone Core) `core.token`, `core.port`, `core.lock`
and an append-oriented `events.db` notification archive. No external runtime is
enabled by default and no hardware capability is claimed. See
[Configuration Policy](docs/operations/CONFIGURATION.md).

Standalone Core: `python -m orion.core` (or `orion-core` after reinstalling the
editable package). Workstation remote mode: `python -m orion --core-mode remote`.

## Repository map

```text
.
├── README.md
├── VISION.md
├── ARCHITECTURE.md
├── AGENTS.md
└── docs/
    ├── architecture/       # contracts, data model, event and security design
    ├── agent-guides/       # task-ready instructions for implementation agents
    ├── decisions/          # architecture decision records
    ├── implementation/     # roadmap, phase gates, testing strategy
    └── operations/         # Windows setup, configuration, diagnostics, recovery
```

The initial documentation tree is intentionally established before application code. Implementation should add code and tests phase by phase rather than scaffolding every future subsystem at once.

## Non-negotiable project principles

- One assistant identity, one central objective manager, and one coherent memory/learning history.
- Capabilities are modular tools and procedures, not separate resident personalities.
- The model proposes actions; deterministic application code enforces permissions.
- Autonomy never grants permission.
- The UI is a client of the background agent, not its process owner.
- Memory and experience survive model replacement.
- Base model and adapter are loaded as one validated Model Profile.
- Training examples are curated; conversations are never indiscriminately used as training data.
- Candidate adapters are evaluated and require user approval before promotion.
- External agents and integrations inherit Orion's permission boundaries.
- No fake telemetry, fake training results, or mock functionality presented as real.
- No destructive, externally visible, or irreversible action without the configured approval.
- Windows-first development and PowerShell-first instructions.

## Initial development target

The first implementation phase is limited to a polished PySide6 Operations Centre shell using clearly labelled mock state. The background service, model runtime, automation, voice, and learning engine are later phases. See the roadmap and Phase 1 agent guide.

## Hardware context

The initial target machine is a Windows workstation with an Intel i7-6700K, 32 GB RAM, a GTX 1660 6 GB, and an intended secondary ASUS ROG STRIX GTX 980 4 GB for resident inference. The GTX 980 installation and runtime compatibility are not yet validated. Do not assume Maxwell support in current PyTorch, bitsandbytes, or other CUDA-dependent packages. Keep the known-working GTX 1660 training environment unchanged during hardware validation.

Hardware details are planning context, not permission to hard-code device assumptions. Runtime discovery and capability reporting must be implemented.

## Contribution and agent workflow

Every change must be scoped to an approved roadmap phase, tested, reviewed as a diff, and documented. Agents must not modify other repositories or projects. Do not merge, force-push, or publish changes without explicit user approval. See [AGENTS.md](AGENTS.md).

## Naming

- Product and assistant identity: **Orion**
- Desktop application: **Orion Workstation**
- Background supervisor/service: **Orion Core**
- Central assistant runtime: **Orion Agent**
- Persistent knowledge subsystem: **Orion Memory**
- Reviewed improvement pipeline: **Orion Evolution**
- Capability framework: **Orion Skills**

The name Orion is independent of the model, inference backend, and hardware used to run it.
