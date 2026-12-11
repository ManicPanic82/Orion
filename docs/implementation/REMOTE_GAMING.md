# Remote gaming access

The Gaming page now works when the Workstation is a remote client of a separate
Orion Core. Previously the destination was replaced by `UnavailablePage` in
remote mode.

## Core API endpoints

Authenticated loopback, read-only:

| Method | Path | Purpose |
|---|---|---|
| GET | `/gaming/state` | Selected/foreground window, capture state, action scope, session descriptor, episode count |
| GET | `/gaming/episodes` | Episode summaries (counts, reward, success metrics) |
| GET | `/gaming/episodes/{id}` | One episode summary |

The session descriptor carries `kind`, `is_mock`, `is_available`,
`unavailable_reason`, `last_error` and delivered-action count, so the remote
page renders the same MOCK / unavailable labels as an embedded one.

Responses deliberately omit observation image data and free-text notes: the page
only ever displays counts, rewards and success metrics.

## Workstation adapter

`orion.ui.remote_gaming.RemoteGamingManager` implements the manager surface
`GamingViewModel` uses (`selected_window`, `foreground_window`,
`capture_state`, `is_action_allowed`, `list_episodes`); `RemoteGamingSession`
implements the session descriptor surface (`is_mock`, `is_available`,
`unavailable_reason`, `last_error`, `delivered_action_count`,
`is_action_allowed`). `MainWindow` builds the real page in remote mode with
`GamingViewModel(RemoteGamingServices(...))`.

The page remains read-only: capture start/stop and input are Core-owned and are
not exposed as remote controls.

## Evidence

- `tests/unit/test_core_api_client.py` covers state, episode list, episode
  detail and the 404 path.
- `tests/qt/test_remote_gaming_page.py` starts a real Core with a deterministic
  session and recorded episode, builds a remote `MainWindow`, and verifies the
  Gaming page is `OPERATIONAL` with the selected window and episode row.
- Embedded gaming manager/view-model/page tests continue to cover the
  in-process path.
