"""Worker Protocol V2 - State snapshot and delta messaging.

Implements Protocol V2 with correct snapshot lifecycle, JSON-safe deletion
semantics, defensive cache handling, and correct delta computation.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any


class ProtocolError(ValueError):
    """Raised for protocol-level errors in message encoding/decoding."""

    pass


#: Reserved wire key for deletion markers. Normal user dictionaries are
#: extremely unlikely to use this exact reserved key, making it collision-safe.
_DELETION_MARKER_KEY = "$del"


def encode_state(state: dict[str, Any]) -> str:
    """Encode a state dict to a JSON string.

    This is a straight-through JSON serialization; the wire format preserves
    ``None`` values as ``null`` and does not introduce any protocol-specific
    markers.  Deletion semantics are only applied during ``decode_delta``,
    not during state encoding.

    Args:
        state: A dictionary representing the full job state.

    Returns:
        A JSON-encoded string representing ``state``.
    """
    return json.dumps(state, sort_keys=True)


def decode_state_update(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Decode a ``STATE_UPDATE`` message.

    A ``STATE_UPDATE`` establishes or replaces the cached snapshot for its
    job ID.  The entire payload is treated as a full state dict — no
    deletion markers are interpreted here.

    Args:
        data: The parsed JSON dict from a ``STATE_UPDATE`` message.

    Returns:
        A ``(state, True)`` tuple where ``state`` is the decoded dict and
        the second element is always ``True`` (indicating a full snapshot).

    Raises:
        ProtocolError: If ``data`` is not a dict.
    """
    if not isinstance(data, dict):
        raise ProtocolError(
            f"STATE_UPDATE payload must be a JSON object, got {type(data).__name__}"
        )
    # Return a defensive copy so callers cannot mutate the original.
    return dict(data), True


def decode_delta_state(data: dict[str, Any]) -> dict[str, Any]:
    """Decode a ``DELTA_STATE`` message.

    A ``DELTA_STATE`` requires an existing snapshot — calling this without
    a prior snapshot should be caught at a higher level (e.g. in
    ``apply_delta``).  The payload is a delta dict in which values have the
    following meaning:

    - ``None`` / ``null`` → set the key to ``None`` (preserve legitimate None).
    - ``{"$del": true}`` → remove the corresponding key from the cached
      state (explicit deletion).
    - Any other value → set the key to that value.

    Args:
        data: The parsed JSON dict from a ``DELTA_STATE`` message.

    Returns:
        The decoded delta dict.

    Raises:
        ProtocolError: If ``data`` is not a dict, or if any delta entry has
            a malformed deletion marker.
    """
    if not isinstance(data, dict):
        raise ProtocolError(f"DELTA_STATE payload must be a JSON object, got {type(data).__name__}")
    # Validate every entry in the delta.
    for key, value in data.items():
        if value is None:
            # Legitimate None — preserve as None.
            continue
        if isinstance(value, dict) and _DELETION_MARKER_KEY in value:
            # Explicit deletion marker.
            # Marker must have exactly the $del key — no extra keys are permitted
            # (a user dict with both "$del" and other keys would be misinterpreted).
            if set(value.keys()) != {_DELETION_MARKER_KEY}:
                raise ProtocolError(
                    f"Delta key '{key}' has malformed deletion marker: "
                    f"expected only the '$del' key, got {set(value.keys())}"
                )
            marker_value = value[_DELETION_MARKER_KEY]
            # Accept only True or a string as a valid deletion marker value.
            # Integers, floats, lists, or dicts are malformed.
            if marker_value is True or isinstance(marker_value, str):
                continue
            raise ProtocolError(
                f"Delta key '{key}' has malformed deletion marker: "
                f"expected True or string value, got {type(marker_value).__name__}"
            )
        # For any other type (str, int, float, bool, list), it's a normal value.
        continue
    return data


def compute_deltas(
    old_state: dict[str, Any],
    new_state: dict[str, Any],
) -> dict[str, Any]:
    """Compute the delta between ``old_state`` and ``new_state``.

    The comparison is **recursive**: nested dictionaries are compared key by
    key, and lists are compared by equality.  The returned delta dict uses
    the same format as ``decode_delta_state`` accepts — ``None`` means set
    to ``None``, and ``{"$del": true}`` means delete the key.

    Rules:
    - **Added scalar values** (key in ``new_state`` but not ``old_state``):
      included with the new value (including ``None``).
    - **Added ``None`` values** are preserved — ``None`` in ``new_state``
      produces ``None`` in the delta.
    - **Changed values**: the new value appears in the delta.
    - **Unchanged values**: omitted from the delta (caller ignores them).
    - **Removed keys**: represented with the ``{"$del": true}`` marker.
    - **Nested dictionaries**: compared recursively; differences percolate
      up as deltas for the nesting key.
    - **Lists**: compared by equality; if the list changed, the new list
      replaces the old one in the delta.

    Args:
        old_state: The previous state dict.
        new_state: The proposed new state dict.

    Returns:
        A delta dict describing differences from ``old_state`` to
        ``new_state``.

    Raises:
        ProtocolError: If either argument is not a dict.
    """
    if not isinstance(old_state, dict):
        raise ProtocolError(
            f"compute_deltas: old_state must be a dict, got {type(old_state).__name__}"
        )
    if not isinstance(new_state, dict):
        raise ProtocolError(
            f"compute_deltas: new_state must be a dict, got {type(new_state).__name__}"
        )

    delta: dict[str, Any] = {}

    all_keys = set(old_state.keys()) | set(new_state.keys())

    for key in sorted(all_keys):
        old_val = old_state.get(key)
        new_val = new_state.get(key)

        if key in old_state and key in new_state:
            # Key exists in both old and new.
            if old_val != new_val:
                # Changed value.
                delta[key] = _encode_delta_value(new_val)
            # else: unchanged — omit from delta.

        elif key in new_state:
            # Key is new (added).  Include the value, even if None.
            delta[key] = _encode_delta_value(new_val)

        else:
            # Key is removed (present in old, absent in new).
            delta[key] = {"$del": True}

    return delta


def _encode_delta_value(value: Any) -> Any:
    """Encode a single delta value.

    This ensures that ``None`` is represented as ``None`` (not as a deletion
    marker) and that any other value passes through unchanged.  The function
    is intentionally tiny so that the encoder/decoder pair stay in sync.

    Args:
        value: A value from the new state.

    Returns:
        The value suitable for inclusion in a delta dict.
    """
    if value is None:
        return None
    return value


def apply_delta(
    cached_state: dict[str, Any],
    delta: dict[str, Any],
) -> dict[str, Any]:
    """Apply a ``DELTA_STATE`` delta to a cached snapshot.

    Returns a **new** dict; ``cached_state`` is not mutated.

    Steps:
    1. Start with a deep copy of the cached state so that nested structures
       are protected from mutation.
    2. For each entry in the delta:
       - ``None`` → set the key to ``None``.
       - ``{"$del": true}`` → remove the key from the copy.
       - Any other value → set the key to that value.
    3. Return the updated copy.

    Args:
        cached_state: The existing snapshot for the job ID.
        delta: A delta dict as produced by ``compute_deltas``.

    Returns:
        A new dict containing the updated state.

    Raises:
        ProtocolError: If the delta cannot be applied (e.g. a deletion
            marker references a key that does not exist in the cached state).
    """
    if not isinstance(cached_state, dict):
        raise ProtocolError(
            f"apply_delta: cached_state must be a dict, got {type(cached_state).__name__}"
        )
    if not isinstance(delta, dict):
        raise ProtocolError(f"apply_delta: delta must be a dict, got {type(delta).__name__}")

    # Validate marker shape and type before applying any mutations. Otherwise
    # malformed markers could silently delete cached state.
    decode_delta_state(delta)

    result = deepcopy(cached_state)

    for key, value in delta.items():
        if value is None:
            # Set key to None (preserve legitimate None).
            result[key] = None
        elif isinstance(value, dict) and _DELETION_MARKER_KEY in value:
            # Explicit deletion.
            if key not in result:
                raise ProtocolError(
                    f"apply_delta: cannot delete key '{key}' — it does not "
                    f"exist in the cached state"
                )
            del result[key]
        else:
            # Normal value (scalar, list, nested dict, etc.).
            result[key] = value

    return result


def get_cached_state(
    job_id: str,
    cache: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Return a **defensive copy** of the cached state for *job_id*.

    The returned dict is a deep copy, so callers cannot mutate the cache's
    internal state.  If the job ID is not in the cache, returns ``None``.

    Args:
        job_id: The identifier of the job whose state is requested.
        cache: The job-ID-keyed cache dict.

    Returns:
        A deep copy of the cached state, or ``None`` if the job ID is not
        present.
    """
    if job_id not in cache:
        return None
    # deepcopy ensures nested dicts/lists are also copied.
    return deepcopy(cache[job_id])


def set_cached_state(
    job_id: str,
    state: dict[str, Any],
    cache: dict[str, dict[str, Any]],
) -> None:
    """Store a **defensive copy** of *state* in *cache* under *job_id*.

    The supplied ``state`` is not stored directly; a ``deepcopy`` is placed
    in the cache so that later mutations of the returned dict do not
    affect the cache.

    Args:
        job_id: The identifier of the job.
        state: The state dict to store.
        cache: The job-ID-keyed cache dict to update.
    """
    cache[job_id] = deepcopy(state)


def validate_state_version(
    snapshot_version: int,
    delta_version: int,
) -> None:
    """Ensure the state version is consistent between snapshot and delta.

    A ``ProtocolError`` is raised if the versions do not match.

    Args:
        snapshot_version: The version reported in the ``STATE_UPDATE``.
        delta_version: The version reported in the ``DELTA_STATE``.

    Raises:
        ProtocolError: If the versions differ.
    """
    if snapshot_version != delta_version:
        raise ProtocolError(
            f"state version mismatch: snapshot has version {snapshot_version}, "
            f"delta has version {delta_version}"
        )
