# UI Mock Audit

**Scope:** every MOCK marker or mock-backed feature in `src/orion/ui`, plus the
explicitly labelled mock provider the UI is tested against.

The project rule remains unchanged: a mock is explicit and visibly labelled, and a
mock never reports itself as a real connected component. "Fully working" here means
the mock-backed UI path performs real UI work (state transitions, streaming,
cancellation, approval bookkeeping) while saying it is simulated - not that it
performs real inference or side effects.

## Findings and resolutions

| Surface | Before | Resolution |
|---|---|---|
| Navigation rail `MockBadge` | Always visible, even on a real Core provider | Visibility now follows `provider.is_mock` and is refreshed on navigation |
| Status-bar `MockBadge` | Set once at construction | Same provider-driven refresh; no stale marker after connecting |
| Command Centre heading `MockBadge` | Always visible | Follows `snapshot.is_mock` on every refresh |
| Command Centre agent/model cards | Started with a hardcoded `MOCK` pill | Start as `CHECKING` and are replaced by authoritative status |
| Command Centre autonomy card | Parsed free-text agent detail and always fell back to `Level 1` / `MOCK`, regardless of the enforced mode | Reads the Permission Gateway mode from the provider (embedded) or the Core snapshot (remote); unknown/failed reads show `UNKNOWN` |
| Command Centre task pills | `warning` was not a valid pill tone (rendered as `unavailable`); running/pending tasks used the `mock` tone | Every state maps to a valid tone; `SIMULATED` is the only mock-tone task state |
| Capability matrix | Voice, delegation and gaming rows used `is_available` only, so a mock provider could be reported `REAL`; planner had no mock check; learning was absent | Each row checks `is_mock` first; a Learning row distinguishes `MOCK`, `REAL` and `UNAVAILABLE` |
| Settings "About" note | Always claimed planning/inference "remain deterministic mocks", even when the provider reported real inference | Generated from the reported provider facts |
| `MockStateProvider` Resident AI | Status reported unloaded; streaming raised; cancel returned `False` | Reports a connected **mock** model, streams a deterministic chunked `[MOCK]` reply, persists both messages, and supports cancellation |
| `MockStateProvider` approval | `approve_task` / `reject_task` raised | Record simulated approval/rejection without ever claiming execution |
| Experience & Learning trainer | `LearningManager` silently defaulted to `MockTrainerConnector`; the page always said `MOCK trainer`; evaluate/promote actions passed the wrong identifiers | No implicit mock: the connector is `None` unless injected. The page shows `Trainer UNAVAILABLE` and disables submission, shows `MOCK trainer` only for an explicit mock, and `Trainer connected` for a real connector. `RealTrainerConnector` is composed when Core receives a `trainer_transport`; the Unsloth CLI transport (`orion.learning.unsloth_transport`) is enabled with `ORION_UNSLOTH_MODEL`. Evaluate now uses the registered dataset id/checksum/eval count, promote uses the candidate's passing evaluation, and runs can be refreshed/cancelled |
| Voice / Delegation / Gaming / Model Manager / Resident AI labels | Conditional on `is_mock` | Verified truthful; unchanged |

## Remaining external boundaries

These are not UI mocks and cannot be completed inside this repository without
external infrastructure:

- Trainer GPUs, model weights and downloads for the Unsloth CLI (the transport
  itself is implemented in `orion.learning.unsloth_transport`; see
  `docs/implementation/UNSLOTH_TRAINER.md`).
- A running local model endpoint (Ollama / LM Studio / llama.cpp) for real inference.
- A selected game window for live capture.
- A microphone/audio runtime for speech capture.

Each is reported as `UNAVAILABLE` with a reason, never as a working mock.

## Evidence

```text
python -m pytest -q
1132 passed in 132.08s

ruff check <all changed files>
All checks passed!
```

An offscreen audit of the shipped default composition reports:

```text
== real Core provider (default) ==
provider.is_mock           : False
nav MOCK badge hidden      : True
status-bar MOCK badge hidden: True
command-centre MOCK hidden : True
autonomy pill              : SUPERVISED | operational

== labelled mock provider ==
provider.is_mock           : True
nav MOCK badge hidden      : False
status-bar MOCK badge hidden: False
command-centre MOCK hidden : False
autonomy pill              : SIMULATED | mock

capability matrix (real Core, default)
Planner      REAL         RulesPlanner deterministic planning; no model inference.
Voice STT    REAL         faster-whisper (CTranslate2) adapter.
Voice TTS    REAL         pyttsx3/SAPI adapter.
Delegation   REAL         RealDelegationProvider; local model transport.
Gaming       UNAVAILABLE  No selected window.
Learning     UNAVAILABLE  No trainer connector.
```
