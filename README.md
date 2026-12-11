# Orion

**An intelligence that evolves.**

Orion is a local-first, persistent personal AI workstation: one integrated assistant that accepts objectives, plans and performs permitted work, uses modular capabilities, remembers useful context, learns from reviewed experience, and improves through evaluated model updates.

This repository is the source of truth for Orion's product vision, architecture, engineering rules, subsystem contracts, implementation roadmap, and operational guidance.

## Project status

**Implementation baseline:** `integration/vertical-slice`. The default `main` branch remains the documentation baseline; clone the integration branch to obtain the current application implementation.

**Current state:** Orion has a working PySide6 Workstation, resident Core/Agent pipeline, durable task and memory stores, Permission Gateway, approval-driven capability execution, local model-host integration, filesystem and web capabilities, voice providers, local delegation transport, automation, and a capability/health UI. These are implemented foundations, not a claim that every subsystem is production-complete.

**Resident model:** A real OpenAI-compatible local model host and model-driven planner are implemented. The documented live validation used `qwen2.5-coder:3b` on Ollama with the GTX 1660. A separate, configuration-specific test validated Orion chat and planning through llama.cpp on the GTX 980. The active model/profile is determined by the user's provider configuration; neither model nor GPU is hard-coded as universally supported. Runtime failures are classified (out-of-memory, disconnect, malformed stream) and the Workstation reports busy, unavailable, recovering or failed states instead of a fake ready state.

**Hardware:** The GTX 980 (Maxwell 5.2) is installed and has been validated for one llama.cpp CUDA inference configuration: `qwen2.5-coder:3b`, Q4_K_M, context 8192, with measured sustained generation. This does not imply general Maxwell support. CTranslate2 CUDA STT fails on the GTX 980, and Ollama cannot reliably pin a model to that card. The GTX 1660 remains the faster validated inference device and the intended training device. Two GPUs do not pool VRAM. See [GTX 980 validation](docs/implementation/GTX980_MAXWELL_VALIDATION.md).

**Voice:** Real STT/TTS adapters, a Windows global push-to-talk hotkey, endpointing, TTS interruption, and a `sounddevice` capture backend with input-device enumeration and selection are implemented. This workstation exposes no microphone input device, so live microphone capture is not validated here. Voice input must therefore be treated as unavailable on this machine until a physical microphone is tested. Speech output is separately validated.

**Delegation and gaming:** The bounded local delegation transport is implemented; an external agent/network transport is not validated. A selected-window adapter exists, but a complete live gaming/visual-action learning loop is not yet delivered or validated.

**Learning:** Experience and dataset foundations exist. The real trainer connector, held-out evaluation, candidate promotion, and rollback still require a real trainer configuration and end-to-end validation.

**Security:** Side effects remain behind deterministic permission checks and explicit approvals. Automation is default-deny and scoped, but OS-level process isolation (for example restricted tokens or Job Objects) remains outstanding. Credential Manager/DPAPI protect application secrets at rest; they do not protect against malicious code already running as the same Windows user.

Do not interpret planned functionality as implemented functionality. UI and diagnostics must distinguish mock, unavailable, degraded, unvalidated, and operational states. See the [completion roadmap](docs/implementation/COMPLETION_ROADMAP.md) for remaining gates and user/environment dependencies.

## Start here

Read these documents in order before changing the architecture or implementing a subsystem:

1. [VISION.md](VISION.md) — product intent, principles, scope, and non-goals.
2. [ARCHITECTURE.md](ARCHITECTURE.md) — system boundaries, runtime topology, and major data flows.
3. [AGENTS.md](AGENTS.md) — mandatory instructions for every coding agent.
4. [Implementation roadmap](docs/implementation/ROADMAP.md) — phases, dependencies, and exit criteria.
5. [Completion roadmap](docs/implementation/COMPLETION_ROADMAP.md) — current completion gates and outstanding validation.
6. [Architecture decisions](docs/decisions/README.md) — decisions and their rationale.
7. [Subsystem guides](docs/agent-guides/README.md) — implementation instructions for individual components.

## Running Orion Workstation

Target: Windows 10/11 x64, CPython 3.12, PySide6 6.12.x.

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
- Launching Orion again raises the existing window instead of opening a duplicate.
- `--minimised` starts with no visible window; this is what the login entry uses.
- Login autostart is offered once and can be changed in Settings (ADR-010).

Checks:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe scripts\check_docs_links.py
.\.venv\Scripts\python.exe scripts\smoke_launch.py --offscreen
```

Mutable state lives under `%APPDATA%\Orion`: versioned `settings.json` for UI preferences, opt-in `providers.json` descriptors, the authoritative `orion.db` SQLite store, and (for standalone Core) protected Core credentials and an append-oriented notification archive. No external runtime is enabled without explicit provider configuration. See [Configuration Policy](docs/operations/CONFIGURATION.md).

Standalone Core: `python -m orion.core` (or `orion-core` after reinstalling the editable package). Workstation remote mode: `python -m orion --core-mode remote`.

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

## Hardware context

The current validation workstation has an Intel i7-6700K, 32 GB RAM, a GTX 1660 6 GB, and an ASUS GTX 980 4 GB. Runtime discovery and per-backend capability reporting are mandatory. Do not assume VRAM pooling or general Maxwell compatibility across CUDA libraries. Preserve the known-working GTX 1660 training environment and do not change the user's Python/CUDA installation without explicit approval.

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
