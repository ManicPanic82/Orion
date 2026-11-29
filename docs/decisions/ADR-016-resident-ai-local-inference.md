# ADR-016: Resident AI uses the configured local OpenAI-compatible endpoint

- **Status:** Accepted for Milestone 3
- **Date:** 2026-11-27
- **Decision owner:** Orion product owner

## Context

Orion already has a `ModelHost` adapter boundary, `ModelManager`, model-backed
planner and permission-gated task pipeline. Resident AI was still a simulated
page. Building another inference stack would duplicate the existing model
architecture and make task planning disagree with chat configuration.

## Decision

Resident AI uses `ModelManager.host`. The first real adapter talks to the
OpenAI-compatible `/v1/models` and `/v1/chat/completions` endpoints exposed by
Ollama and LM Studio. It uses standard-library HTTP, streams server-sent events,
and accepts only an HTTP loopback endpoint. No weights are downloaded or run by
Orion. External providers remain opt-in; mock remains the default.

Conversation records and messages are persisted in Core's existing SQLite
database. Embedded UI calls Core services; remote UI uses authenticated Core
API routes. The UI performs Core and model operations on workers. Stopping a
response requests cancellation and marks the stored turn cancelled after the
host returns. It does not assert that inference has stopped before that point.

Resident AI never invokes capabilities from generated text. “Create task” is an
explicit user action routed through the existing objective/task pipeline and
Permission Gateway. This feature does not broaden capability execution rights.

## Configuration

The version 2 provider document selects `provider_mode: "external"` and one
`model_host` descriptor. Ollama defaults to `http://127.0.0.1:11434/v1`;
LM Studio defaults to `http://127.0.0.1:1234/v1`. `model` must match an ID
returned by `/v1/models`. A server key, if needed, is read from the named
environment variable and is never stored in `providers.json`.

## Consequences and limits

- Ollama/LM Studio versions and model IDs vary; a configured model is verified
  at connection time and failures remain visible in the Resident AI status.
- Only local loopback HTTP is supported. Remote hosts, TLS and arbitrary
  compatible APIs are deliberately excluded to keep conversation data local.
- Cancellation is cooperative over the streaming request. A server may finish
  compute after its client connection closes; Orion does not report confirmed
  stop until the request handler exits.
- Conversations are stored locally in the Core SQLite database. This ADR does
  not define encryption-at-rest or cross-user conversation separation.
- No actual local model service or GPU performance is claimed by unit tests.

## Validation

Use local HTTP fakes for model-list and streamed-completion contracts, Core API
round trips for remote mode, and offscreen Qt tests for UI responsiveness.
Physical endpoint and model behaviour must be reported separately from mocks.
