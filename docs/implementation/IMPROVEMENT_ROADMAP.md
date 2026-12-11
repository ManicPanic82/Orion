# Orion Improvement Roadmap

Status: **proposal** (2026-12-11). This document complements
[ROADMAP.md](ROADMAP.md) and [COMPLETION_ROADMAP.md](COMPLETION_ROADMAP.md); it
does not replace their phases or exit criteria.

Baseline assumed: the `integration/vertical-slice` working tree as validated on
2026-12-10/11 (1090 tests passing, ruff clean), with SQLite FTS5 RAG memory,
approval-driven capabilities (filesystem, web, desktop, automation), Kokoro
neural TTS with a SAPI fallback, faster-whisper STT, and an embedded Core.

## Resident model change: Qwen 3.5 4B

The resident model is moving from `qwen2.5-coder-3b` to **Qwen 3.5 4B**. Do not
assume the old model's context limit, prompt-following, JSON reliability, or
tool-calling behaviour carries over. R0 measures the new model before any
prompt or planner work depends on it.

## Guiding rules

- Measure before tuning: no prompt budget, timeout, or planner format changes
  without a recorded measurement.
- Preserve the permission-first architecture; autonomy never grants permission.
- Keep mock, unavailable, degraded, and operational states explicit.
- One workstream at a time per subsystem; each phase ends green
  (`ruff check src tests`, full `pytest`, and a launch smoke test).
- Model weights, datasets, and benchmark artifacts stay out of git.

## Priority and effort legend

- **P0** blocks daily usability · **P1** high value · **P2** polish
- **S** < 1 day · **M** 1–3 days · **L** 1–2 weeks

## Phase R0 — Resident model validation (P0, S)

Goal: Qwen 3.5 4B is configured, measured, and honestly reported.

Tasks:
- Configure the model in `providers.json` (`llama_cpp`) and record the exact
  model file, quantization, context size, and GPU assignment.
- Measure: load time, prompt-processing and generation tokens/s, peak VRAM/RAM,
  first-token latency, and behaviour at 2k/4k/8k context.
- Validate chat formatting, multi-turn memory, JSON/plan output for
  `ModelPlanner`, and tool-call support (if the template offers it).
- Re-run the Resident AI prompt probes (identity, hardware, web availability,
  task handoff) and record actual replies in
  `docs/implementation/MODEL_RUNTIME_VALIDATION.md`.

Exit criteria: measured numbers are documented; `providers.json` points at the
new model; chat and planning work end-to-end; failure modes degrade honestly.

## Phase R1 — Startup performance (P0, M)

Goal: the window is interactive within seconds, not minutes.

Evidence: a single thread burned ~2 minutes of CPU before the window settled on
the current machine.

Tasks:
- Instrument startup (per-phase timings, thread names) and identify the busy
  thread; record a profile before changing anything.
- Move blocking work off the GUI thread (model/server readiness, store
  migrations, learning/memory dataset scans, page construction).
- Construct pages lazily on first navigation; keep the shell responsive.
- Show real progress ("starting Core", "loading model") instead of a frozen
  window; keep the tray usable during startup.
- Add a startup budget test that fails if synchronous GUI-thread work exceeds a
  documented threshold.

Exit criteria: window interactive < 5 s, services ready reported explicitly,
no "not responding" window, profile committed in the phase report.

Progress (2026-12-11): the main startup hot spot was identified with
`faulthandler` all-thread dumps - the GUI thread imported `faster_whisper`,
which loads CTranslate2 and its native CUDA libraries (minutes of CPU on a cold
start). Runtime detection now uses `find_spec` and the native stack is imported
on first transcription; the main thread reaches the Qt event loop before the
first 15 s dump, and `create_stt_provider()` takes ~0.17 s.

Measured startup timeline (2026-12-11, i7-6700K / Windows 11, isolated copy of
the real data directory, `py-spy` + a 20 ms GUI heartbeat; llama.cpp disabled in
the copy so no second server fights the running instance):

| Phase | Before this pass | After |
| --- | --- | --- |
| `import orion.app` (incl. PySide6) | ~1.05 s | ~1.06 s |
| `QApplication` + stylesheet | ~20 ms | ~20 ms |
| settings + login-startup probe | ~3 ms | ~3 ms |
| `CoreStateProvider` (`OrionCore` + services) | ~135-150 ms | ~140 ms |
| `MainWindow` construction | every page (eager) | ~40 ms (active page + Command Centre) |
| window shown / interactive | ~1.64-1.73 s | ~1.32 s |
| Core started (no managed server) | ~2.7 s | ~1.38 s |
| first authoritative snapshot | ~1.66 s | ~1.40 s |

The "before" column was measured in this session with lazy pages already
present but the duplicate initial refresh and the lazy-Core regression in
place; the eager all-pages baseline was the earlier two-minute CPU burst
described above. With the real managed llama.cpp server enabled,
`llama-server` took ~25 s to load `qwen2.5-coder-3b` (from its own log); that
load runs on a Core worker and does not block the window. The interpreter and
import floor (~1.1 s) is the largest remaining unavoidable part of
time-to-interactive.

Changes in this pass:
- Pages are registered as factories and constructed on first navigation; the
  active page is built at launch.
- `MainWindow.start_provider()` always ensures Command Centre exists first. A
  lazy page must never mean a lazy Core: previously, if the last active page
  was not Command Centre, the provider was silently never started.
- Command Centre skips its duplicate initial snapshot while the Core start
  worker is already loading one.
- The status bar reports real phases while Core starts ("Starting Orion Core…",
  "Starting the model server…", "Loading the resident model…", "Orion Core
  ready" / "Orion Core unavailable: …"), polled from Core, model-manager and
  llama-server state - not a scripted animation.
- The task list lives in a `QScrollArea`, so its unbounded height-for-width no
  longer propagates into the page layout.
- Command Centre skips re-rendering when the authoritative snapshot and autonomy
  mode are unchanged, so plain navigation no longer rebuilds ~1000 widgets.
- `tests/qt/test_startup_budget.py` guards the structural budget: lazy pages,
  provider start off the GUI thread, Command Centre as the connection driver,
  real progress phases, and no duplicate initial refresh. It asserts no
  wall-clock values.

Remaining bottleneck (not closed): a Command Centre rebuild for a *changed*
snapshot still blocks the GUI thread while the task card is laid out. Measured
~7 s with the scroll area (was ~20 s without it, and ~45 s on the native
platform) for 50 tasks / ~1000 labels; an unchanged re-show is now ~0.17 s.
`py-spy --native` shows HarfBuzz text shaping inside `QLabel` height-for-width
during the task-list layout, not one-time polishing (`ensurePolished` for all
labels is ~90 ms). The next step is lazy per-task details or a model/view task
list; reducing the 50-task window alone would not remove the freeze.

Follow-up (2026-12-11): task entries are now reused while their `TaskSummary`
is unchanged, and step output is built only when the user expands "Show output".
On a synthetic 50-task snapshot (3 output steps each) the rebuild dropped from
~0.85 s to ~0.09 s, and an unchanged snapshot to ~0.02 s; approval previews stay
visible because they inform the decision. `tests/qt/test_command_centre_task_rendering.py`
covers reuse, lazy expansion, and removal. The residual cost after a change is
still text shaping of the visible labels, so a model/view task list remains the
option for eliminating it entirely.

## Phase R2 — Chat grounding and honesty (P0, M)

Goal: Orion describes itself from live state and never denies capabilities it
actually has.

Evidence: it claimed it could "access Orion", flatly denied web access, and
gave confusing hardware answers.

Tasks:
- Build the self-description from the live capability registry, voice engine,
  model runtime, and hardware manager instead of hard-coded prose.
- State precisely what chat can do (web research with confirmation, memory
  recall) and what requires the task pipeline.
- Add a small "facts" block (name, model, platform, data directory, privacy
  boundary) and forbid inventing hardware.
- Create a prompt regression suite of 15–20 probes with expected constraints;
  run it against the resident model and record pass rates.
- Tune with few-shot examples and shorter instructions if the 4B model loses
  constraints.

Exit criteria: probe suite ≥ 90% constraint-compliant; no false capability
denial or invention in the recorded run.

## Phase R3 — Capability contracts and permission UX (P1, M)

Goal: malformed capability contracts fail at registration, and approvals are
usable inside the chat.

Tasks:
- Validate `input_schema`/`output_schema` at registration; reject unsupported
  keywords and missing `type`.
- Declare input schemas for `web.search`, `web.fetch`, `desktop.*`; add a
  `web.read` scope and bind `web.fetch` approvals to the exact URL.
- Add a contract test: every registered handler's representative output passes
  its declared schema.
- Replace the "reply yes" round-trip with an inline Allow/Deny control that
  carries an expiry and a recorded reason; show the pending request in chat.
- Surface recent Permission Gateway audit records on the Approvals page.

Exit criteria: an invalid schema cannot register; every approval is visible,
scoped, expiring, and auditable.

Progress (2026-12-11): `Capability` now rejects unsupported schema keywords,
missing/unknown `type`, malformed `properties`/`required`/`items` and nested
schema errors at construction, so a bad contract fails at registration instead
of execution. `web.search`/`web.fetch`/`desktop.*` declare input schemas, the
web capabilities require the `web.read` scope, and `web.fetch` approvals bind
the exact URL. A contract test validates real handler output against each
declared schema, the Approvals page lists the most recent gateway audit
records, and chat offers inline Allow/Deny controls with a 120 s expiry (the
typed yes/no path still works). The gateway approval records the exact request
arguments; a free-text approval reason is not yet captured.

## Phase R4 — Web research hardening (P1, M)

Goal: web access is dependable and bounded.

Tasks:
- Put search behind a provider interface (`DuckDuckGoHtmlProvider` first,
  optional API-backed provider later); add retry/backoff and a per-turn cache.
- Pin the validated IP for the actual connection to close the DNS-rebinding
  gap, and keep redirect re-validation.
- Add a user-configured domain allow/deny policy; default deny for link-local
  and metadata endpoints (already enforced) plus a warning for credentialed
  URLs.
- Show sources as clickable citations (links are now clickable and savable).
- Bound result count, page size, and total context; record fetch failures in
  the conversation so follow-up questions do not hallucinate.

Exit criteria: a failed search is reported honestly, citations are clickable,
and no private address is reachable through redirects or rebinding.

Progress (2026-12-11): search now goes through a `WebSearchProvider` protocol
(`DuckDuckGoHtmlProvider` is the default) with bounded retry/backoff on
transient failures and a per-instance result cache. `web.fetch` no longer
relies on urllib's redirect handling: each hop is re-validated, the hostname is
resolved once, and the connection is pinned to that validated address while TLS
still verifies the original hostname, closing the DNS-rebinding gap. A
`web` section in `providers.json` now supports `allowed_domains` /
`denied_domains`: denied domains always win, an allowlist restricts fetch
targets (including redirect hops) and filters search results, and empty lists
leave the SSRF guard as the only restriction. Live verification: search
returned 3 results, a repeated query was served from cache,
`https://example.com` fetched HTTP 200, `http://127.0.0.1:8080` was refused, and
a configured allowlist blocked a public non-allowed domain. A failed web
request is also recorded in the conversation and carried into the next model
turn's system prompt, instructing the assistant to report the failure honestly
instead of inventing a cause.

## Phase R5 — Chat ↔ task loop (P1, L)

Goal: a chat request can become an approved task and its result returns to the
conversation.

Tasks:
- Let the resident model propose a structured task/plan from a chat message;
  deterministic code validates it against the registry.
- Surface the AWAITING_APPROVAL step inline (approve/reject) and hand it to the
  existing Permission Gateway flow.
- Stream task progress and the final result back into the conversation.
- Keep "create task from last message" as the explicit fallback.

Exit criteria: "check my project files" in chat → approve once → result appears
in the same conversation, with the same permissions as the task pipeline.

Progress (2026-12-11): read-only chat tasks now follow the same confirmed flow
as web access. Explicit requests ("list files", "system info") are matched
deterministically to a registry capability, restricted to read-only ones
(`fs.list_directory`, `desktop.system_info`), and confirmed inline
(Allow/Deny, 120 s expiry). On confirmation the steps run through
`CapabilityExecutor` and the Permission Gateway, and their bounded output is
injected into the model prompt as labelled local task results. Live check:
"list files" → proposal → yes → the real workspace listing appeared in the
prompt as `fs.list_directory returned: ...`. Side-effecting requests (for
example "notify me that …") now go through the durable task pipeline instead:
the chat generates the real plan, shows it inline, and only after confirmation
does it approve the exact plan hash, run the task under the Permission Gateway,
and return the task result to the conversation. Live check: desktop.notify plan
proposed → yes → task `completed`, approval `approved`,
`desktop.notify returned` in the prompt. Task progress is streamed into the
conversation while the pipeline runs (observed deltas: plan approved →
awaiting_approval/pending → running → completed), so R5's planned scope is
complete.

## Phase R6 — Always-on voice (P1, L)

Goal: hands-free interaction that does not require the window.

Tasks:
- Global push-to-talk hotkey and an optional wake word (local, opt-in).
- VAD-based endpointing for microphone capture; barge-in that stops TTS when
  the user speaks.
- Stream TTS sub-sentence chunks into playback; keep Kokoro sentence
  lookahead.
- Voice picker is done; add speed control and a "test voice" button.
- Microphone privacy indicator and an honest unavailable state (this machine
  exposes no input device).

Exit criteria: hotkey capture works on hardware with a microphone; barge-in
measured; every failure path falls back to text.

Progress (2026-12-11): the global push-to-talk hotkey is implemented
(`GlobalHotkey` on a Win32 message-loop thread with press/release polling),
wired to `VoiceManager` start/stop and STT submission, configurable from
Settings → Voice and restored at startup. VAD endpointing
(`SilenceDetector`) finishes and submits an utterance after silence, and
starting push-to-talk barges in over active speech. TTS chunks long sentences
at clause boundaries and pipelines synthesis with playback; speaking speed and
a test-voice button are in Settings. Wake-word detection is available behind a
`WakeWordDetector` interface with an optional openWakeWord adapter (no model is
bundled); feeding it requires an always-on capture stream, which this
workstation cannot provide without an input device. Remaining: always-on
capture on hardware with a microphone.

## Phase R7 — Memory quality (P2, L)

Goal: long-term recall feels effortless and stays user-controlled.

Tasks:
- Hybrid retrieval: FTS5 BM25 + local sentence embeddings, reciprocal-rank
  fusion, with a strict prompt budget.
- Consolidation: dedup, supersede, confidence decay, and project/global scope
  rules.
- A review screen to accept/edit/delete auto-extracted memories.
- Evaluate recall on a small labelled query set before and after.

Exit criteria: measured recall improvement on the eval set; no SECRET content
in prompts; every auto-extracted memory is reviewable.

Progress (2026-12-11): hybrid retrieval is implemented with a deterministic,
dependency-free hashed n-gram embedder (swappable behind an `EmbeddingProvider`
protocol), a `memory_embeddings` table (schema v3), and reciprocal-rank fusion
of FTS5 BM25 with cosine similarity. `MemoryManager.consolidate()` supersedes
near-duplicate active memories (highest confidence, then newest, kept).
`MemoryManager.decay_confidence()` ages unverified active memories toward a
floor on a configurable half-life while preserving pinned, verified, secret,
superseded, excluded and expired records. The Memory page gained an
"Auto-extracted only" review filter and a "Consolidate duplicates" action. The
labelled recall evaluation (`tests/unit/test_memory_recall_eval.py`) improved
recall@3 from 0.75 (lexical) to 1.0 (hybrid) and precision@3 from 0.25 to 0.33.
Embeddings remain lexical-fuzzy rather than semantic until a model-backed
provider is added.


## Phase R8 — Engineering hygiene (P1, S–M)

Goal: the working tree and repository root reflect reality.

Tasks:
- Commit the current 37 modified files and new modules in coherent, reviewed
  commits (after the user approves).
- Move ad-hoc root reports into `docs/implementation/` or delete stale ones;
  keep `AUDIT_REPORT.md`-style documents out of the root.
- Split `core/services.py` wiring into composition modules by subsystem.
- Add CI gates: ruff, full pytest, offscreen smoke launch, docs link check.
- Refresh README status so it matches measured reality.

Exit criteria: clean `git status`, CI green on a fresh clone, no stale root
artifacts.

Progress (2026-12-11): root reports and benchmark JSON moved to
`docs/implementation/reports/` (repository root now holds only project files),
CI gained an offscreen smoke launch plus a documentation link check
(`scripts/check_docs_links.py`, currently green), the conversation/filesystem/
mock-profile composition helpers moved from `core/services.py` into
`core/composition.py`, and README status reflects the delivered R1/R3/R4/R5/R7
slices. The working tree is still uncommitted: committing requires explicit
user approval.

## Sequencing

| Order | Phase | Priority | Effort | Depends on |
| --- | --- | --- | --- | --- |
| 1 | R0 model validation | P0 | S | Qwen 3.5 4B available |
| 2 | R1 startup performance | P0 | M | R0 (measure on the real model) |
| 3 | R2 chat grounding | P0 | M | R0 |
| 4 | R3 capability contracts | P1 | M | — |
| 5 | R4 web hardening | P1 | M | R3 |
| 6 | R5 chat ↔ task loop | P1 | L | R3 |
| 7 | R6 always-on voice | P1 | L | R0, hardware mic |
| 8 | R7 memory quality | P2 | L | R2 |
| 9 | R8 engineering hygiene | P1 | S–M | continuous |

Quick wins that can ship immediately: R0 measurements, R1 profiling, R3 schema
validation, the startup budget test, and the R8 report cleanup.
