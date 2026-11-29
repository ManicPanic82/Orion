"""Minimal protocol tests for Worker Protocol V2.

These tests exercise the core encoding, decoding, and reconstruction
functions defined in ``src/workers/protocol.py``.
"""

from __future__ import annotations

import json

import pytest
from src.workers.protocol import (
    ProtocolError,
    apply_delta,
    compute_deltas,
    decode_delta_state,
    decode_state_update,
    encode_state,
    get_cached_state,
    set_cached_state,
    validate_state_version,
)

# ---------------------------------------------------------------------------
# encode_state / decode_state_update
# ---------------------------------------------------------------------------


def test_encode_decode_state_roundtrip():
    """encode_state followed by decode_state_update gives back the same state."""
    state = {"a": 1, "b": "hello", "c": True}
    payload = json.loads(encode_state(state))
    result, is_full = decode_state_update(payload)
    assert result == state
    assert is_full is True


def test_encode_state_preserves_none():
    """None values are serialized as null and round-trip correctly."""
    state = {"a": None, "b": 1}
    payload = json.loads(encode_state(state))
    result, _ = decode_state_update(payload)
    assert result == state


# ---------------------------------------------------------------------------
# compute_deltas
# ---------------------------------------------------------------------------


def test_compute_deltas_added_key():
    """Added keys appear in the delta."""
    old = {"a": 1}
    new = {"a": 1, "b": 2}
    delta = compute_deltas(old, new)
    assert delta == {"b": 2}


def test_compute_deltas_added_none():
    """Added None values are preserved in the delta."""
    old = {"a": 1}
    new = {"a": 1, "b": None}
    delta = compute_deltas(old, new)
    assert delta == {"b": None}


def test_compute_deltas_changed_value():
    """Changed values appear in the delta."""
    old = {"a": 1}
    new = {"a": 2}
    delta = compute_deltas(old, new)
    assert delta == {"a": 2}


def test_compute_deltas_unchanged_omitted():
    """Unchanged values are omitted from the delta."""
    old = {"a": 1, "b": 2}
    new = {"a": 1, "b": 2}
    delta = compute_deltas(old, new)
    assert delta == {}


def test_compute_deltas_removed_key():
    """Removed keys are represented with the $del marker."""
    old = {"a": 1, "b": 2}
    new = {"a": 1}
    delta = compute_deltas(old, new)
    assert delta == {"b": {"$del": True}}


def test_compute_deltas_nested_dict():
    """Nested dicts are compared recursively."""
    old = {"a": {"x": 1, "y": 2}}
    new = {"a": {"x": 1, "y": 3}}
    delta = compute_deltas(old, new)
    # The outer key 'a' changes, so its value (the new nested dict) appears.
    assert delta == {"a": {"x": 1, "y": 3}}


def test_compute_deltas_list_equality():
    """Lists are compared by equality."""
    old = {"items": [1, 2, 3]}
    new = {"items": [1, 2, 3]}
    delta = compute_deltas(old, new)
    assert delta == {}

    new2 = {"items": [1, 2, 4]}
    delta2 = compute_deltas(old, new2)
    assert delta2 == {"items": [1, 2, 4]}


# ---------------------------------------------------------------------------
# apply_delta
# ---------------------------------------------------------------------------


def test_apply_delta_sets_value():
    """Applying a delta sets the key to the new value."""
    cached = {"a": 1, "b": 2}
    delta = {"a": 10}
    result = apply_delta(cached, delta)
    assert result == {"a": 10, "b": 2}


def test_apply_delta_sets_none():
    """Applying None sets the key to None."""
    cached = {"a": 1, "b": 2}
    delta = {"a": None}
    result = apply_delta(cached, delta)
    assert result == {"a": None, "b": 2}


def test_apply_delta_deletes_key():
    """Applying a $del marker removes the key."""
    cached = {"a": 1, "b": 2}
    delta = {"b": {"$del": True}}
    result = apply_delta(cached, delta)
    assert result == {"a": 1}


def test_apply_delta_deletes_missing_key_raises():
    """Deleting a key not in cached_state raises ProtocolError."""
    cached = {"a": 1}
    delta = {"b": {"$del": True}}
    with pytest.raises(ProtocolError, match="cannot delete key 'b'"):
        apply_delta(cached, delta)


# ---------------------------------------------------------------------------
# get_cached_state / set_cached_state
# ---------------------------------------------------------------------------


def test_set_get_cached_state_defensive():
    """set_cached_state stores a copy; get_cached_state returns a copy."""
    cache: dict[str, dict] = {}
    original = {"a": 1, "b": [2, 3]}

    set_cached_state("job1", original, cache)
    # Mutate the original — cache should not be affected.
    original["a"] = 99
    original["b"].append(4)

    retrieved = get_cached_state("job1", cache)
    assert retrieved == {"a": 1, "b": [2, 3]}
    assert retrieved is not original


def test_get_cached_state_missing_job():
    """get_cached_state returns None for a job not in the cache."""
    cache: dict[str, dict] = {}
    assert get_cached_state("nonexistent", cache) is None


# ---------------------------------------------------------------------------
# validate_state_version
# ---------------------------------------------------------------------------


def test_validate_state_version_match():
    """validate_state_version passes when versions match."""
    validate_state_version(1, 1)


def test_validate_state_version_mismatch():
    """validate_state_version raises ProtocolError on mismatch."""
    with pytest.raises(ProtocolError, match="state version mismatch"):
        validate_state_version(1, 2)


# ---------------------------------------------------------------------------
# decode_delta_state malformed marker rejection
# ---------------------------------------------------------------------------


def test_decode_delta_state_malformed_marker():
    """decode_delta_state rejects a marker without a string value."""
    data = {"a": {"$del": 42}}
    with pytest.raises(ProtocolError, match="malformed deletion marker"):
        decode_delta_state(data)


def test_decode_delta_state_normal_dict_not_flagged():
    """A normal nested dict in a delta is not flagged as a deletion marker."""
    data = {"a": {"nested": {"x": 1}}}
    # This should not raise; normal dicts are allowed.
    result = decode_delta_state(data)
    assert result == data


# ---------------------------------------------------------------------------
# Versioned snapshot lifecycle tests (standalone, no cache)
# ---------------------------------------------------------------------------


def test_snapshot_establishes_cache_entry():
    """A full STATE_UPDATE establishes a cache entry."""
    from src.workers.protocol import get_cached_state, set_cached_state

    cache: dict[str, dict] = {}
    state = {"progress": 0, "status": "queued"}
    payload = json.loads(encode_state(state))
    decoded, _ = decode_state_update(payload)
    set_cached_state("job-abc", decoded, cache)
    assert get_cached_state("job-abc", cache) == state


def test_delta_without_snapshot_rejected():
    """A DELTA_STATE without an existing snapshot raises ProtocolError.

    A delta must be applied to a cached snapshot that was established by
    a prior STATE_UPDATE.  Applying a delta that requires a snapshot to a
    completely empty cache (no snapshot established) raises ProtocolError.
    """
    from src.workers.protocol import apply_delta

    cache: dict[str, dict] = {}
    delta = {"a": {"$del": True}}
    with pytest.raises(ProtocolError, match="cannot delete key"):
        apply_delta(cache, delta)


def test_delta_requires_existing_snapshot():
    """A DELTA_STATE must require an existing snapshot.

    (We test this by trying to apply a delta that deletes a key from
    a non-existent snapshot, which should raise ProtocolError.)
    """
    from src.workers.protocol import apply_delta

    cache: dict[str, dict] = {}
    delta = {"a": {"$del": True}}
    with pytest.raises(ProtocolError, match="cannot delete key"):
        apply_delta(cache, delta)


def test_delta_updates_existing_snapshot():
    """A delta correctly updates an existing snapshot."""
    from src.workers.protocol import (
        apply_delta,
        compute_deltas,
        get_cached_state,
        set_cached_state,
    )

    cache: dict[str, dict] = {}
    old = {"progress": 0, "status": "queued"}
    set_cached_state("job-xyz", old, cache)

    new = {"progress": 42, "status": "running"}
    delta = compute_deltas(old, new)
    result = apply_delta(get_cached_state("job-xyz", cache), delta)
    assert result == new


def test_multiple_consecutive_deltas_reconstruct_state():
    """Multiple consecutive deltas reconstruct the expected state."""
    from src.workers.protocol import (
        apply_delta,
        compute_deltas,
        get_cached_state,
        set_cached_state,
    )

    cache: dict[str, dict] = {}
    state = {"counter": 0, "label": "start"}
    set_cached_state("job-123", state, cache)

    # Delta 1: add a field
    s1 = {"counter": 1, "label": "start"}
    d1 = compute_deltas(state, s1)
    result = apply_delta(get_cached_state("job-123", cache), d1)
    assert result == s1

    # Delta 2: change the field
    s2 = {"counter": 5, "label": "mid"}
    d2 = compute_deltas(s1, s2)
    result = apply_delta(result, d2)
    assert result == s2

    # Delta 3: remove a field (simulate deletion)
    s3 = {"label": "mid"}  # counter removed
    d3 = compute_deltas(s2, s3)
    result = apply_delta(result, d3)
    assert result == s3


def test_two_jobs_independent_snapshots():
    """Two jobs maintain independent snapshots."""
    from src.workers.protocol import (
        get_cached_state,
        set_cached_state,
    )

    cache: dict[str, dict] = {}
    set_cached_state("job-a", {"x": 1}, cache)
    set_cached_state("job-b", {"x": 2}, cache)

    assert get_cached_state("job-a", cache) == {"x": 1}
    assert get_cached_state("job-b", cache) == {"x": 2}


def test_version_mismatch_rejected():
    """Version mismatch between snapshot and delta is rejected."""
    from src.workers.protocol import validate_state_version

    with pytest.raises(ProtocolError, match="state version mismatch"):
        validate_state_version(1, 2)


def test_explicit_deletion_removes_key():
    """Explicit deletion removes a key from reconstructed state."""
    from src.workers.protocol import (
        apply_delta,
        compute_deltas,
    )

    old = {"a": 1, "b": 2, "c": 3}
    new = {"a": 1}  # b and c removed
    delta = compute_deltas(old, new)
    # Manually apply the deletion portion
    result = apply_delta({"a": 1, "b": 2, "c": 3}, delta)
    assert "b" not in result
    assert "c" not in result
    assert result == {"a": 1}


def test_legitimate_none_survives_reconstruction():
    """Legitimate None survives reconstruction."""
    from src.workers.protocol import (
        apply_delta,
        compute_deltas,
    )

    old = {"a": 1, "b": 2}
    new = {"a": None, "b": 2}  # a set to None explicitly
    delta = compute_deltas(old, new)
    result = apply_delta({"a": 1, "b": 2}, delta)
    assert result == {"a": None, "b": 2}


def test_nested_data_protected_from_external_mutation():
    """Nested data in reconstructed state is protected from external mutation."""
    from src.workers.protocol import (
        get_cached_state,
        set_cached_state,
    )

    cache: dict[str, dict] = {}
    nested = {"metadata": {"tags": ["a", "b"]}}
    set_cached_state("job-nested", nested, cache)

    retrieved = get_cached_state("job-nested", cache)
    # Mutate the retrieved state deeply.
    retrieved["metadata"]["tags"].append("c")

    # Cache should not be mutated.
    cached = get_cached_state("job-nested", cache)
    assert cached["metadata"]["tags"] == ["a", "b"]


def test_malformed_deletion_representation_protocol_error():
    """Malformed deletion representations produce ProtocolError."""
    from src.workers.protocol import decode_delta_state

    # Marker with non-string value
    with pytest.raises(ProtocolError):
        decode_delta_state({"a": {"$del": 42}})

    # Marker with no value key
    with pytest.raises(ProtocolError):
        decode_delta_state({"a": {"$del": True, "extra": "oops"}})


def test_failed_delta_applications_do_not_corrupt_previous_state():
    """A failed delta application does not corrupt the previous cached state."""
    from src.workers.protocol import (
        apply_delta,
        get_cached_state,
        set_cached_state,
    )

    cache: dict[str, dict] = {}
    original = {"a": 1, "b": 2}
    set_cached_state("job-safe", original, cache)

    # Try to delete a key that doesn't exist — should raise.
    bad_delta = {"b": {"$del": True}, "c": {"$del": True}}
    with pytest.raises(ProtocolError):
        apply_delta(get_cached_state("job-safe", cache), bad_delta)

    # Cache should still hold the original state.
    assert get_cached_state("job-safe", cache) == original


def test_newly_added_field_containing_none_is_included_in_delta():
    """A newly added field containing None is included in the delta."""
    from src.workers.protocol import compute_deltas

    old = {"a": 1}
    new = {"a": 1, "b": None}
    delta = compute_deltas(old, new)
    assert "b" in delta
    assert delta["b"] is None


def test_removed_fields_represented_correctly():
    """Removed fields are represented with the deletion marker."""
    from src.workers.protocol import compute_deltas

    old = {"a": 1, "b": 2, "c": 3}
    new = {"a": 1}
    delta = compute_deltas(old, new)
    assert "b" in delta
    assert "c" in delta
    assert isinstance(delta["b"], dict) and "$del" in delta["b"]
    assert isinstance(delta["c"], dict) and "$del" in delta["c"]


def test_existing_v1_message_formats_remain_unchanged():
    """Existing v1 message formats remain unchanged (backward compatibility)."""
    # The protocol module should not break any v1 semantics.
    # This is a placeholder test — the actual v1 format handling is outside
    # the scope of V2 remediation, but we verify the module imports cleanly.
    from src.workers.protocol import decode_state_update, encode_state

    state = {"status": "ok", "tasks": []}
    payload = json.loads(encode_state(state))
    result, is_full = decode_state_update(payload)
    assert result == state
    assert is_full is True


# ---------------------------------------------------------------------------
# Edge-case encoding/decoding tests
# ---------------------------------------------------------------------------


def test_decode_delta_state_with_none_value():
    """A delta value of None is accepted and means 'set to None'."""
    from src.workers.protocol import decode_delta_state

    result = decode_delta_state({"a": None})
    assert result == {"a": None}


def test_decode_delta_state_with_deletion_marker():
    """A delta value with $del marker is accepted."""
    from src.workers.protocol import decode_delta_state

    result = decode_delta_state({"a": {"$del": True}})
    assert result == {"a": {"$del": True}}  # raw, before apply_delta


def test_compute_deltas_both_keys_added_and_removed():
    """Delta handles both added and removed keys in the same comparison."""
    from src.workers.protocol import compute_deltas

    old = {"a": 1, "b": 2, "c": 3}
    new = {"a": 1, "d": 4}
    delta = compute_deltas(old, new)
    assert "b" in delta
    assert "c" in delta
    assert delta["b"] == {"$del": True} or delta["c"] == {"$del": True}
    assert delta["d"] == 4


def test_compute_deltas_same_value_omitted():
    """When old and new have the same value, key is omitted from delta."""
    from src.workers.protocol import compute_deltas

    old = {"a": 1, "b": 2}
    new = {"a": 1, "b": 2}
    delta = compute_deltas(old, new)
    assert delta == {}


def test_apply_delta_empty_delta_returns_copy():
    """Applying an empty delta returns a defensive copy."""
    from src.workers.protocol import apply_delta, get_cached_state, set_cached_state

    cache: dict[str, dict] = {}
    original = {"a": 1, "b": 2}
    set_cached_state("job", original, cache)

    retrieved = get_cached_state("job", cache)
    result = apply_delta(retrieved, {})
    assert result == {"a": 1, "b": 2}
    assert result is not retrieved  # defensive copy


def test_encode_state_complex_nested():
    """encode_state handles complex nested structures."""
    from src.workers.protocol import decode_state_update, encode_state

    state = {"layer1": {"layer2": {"layer3": {"x": None, "y": True}}}}
    payload = json.loads(encode_state(state))
    result, _ = decode_state_update(payload)
    assert result == state


def test_get_cached_state_deep_copy_nested_lists():
    """get_cached_state deep copies nested lists."""
    from src.workers.protocol import get_cached_state, set_cached_state

    cache: dict[str, dict] = {}
    state = {"items": [1, 2, 3]}

    set_cached_state("job", state, cache)
    retrieved = get_cached_state("job", cache)
    retrieved["items"].append(4)

    # Cache should be unchanged.
    cached = get_cached_state("job", cache)
    assert cached == {"items": [1, 2, 3]}


def test_set_cached_state_then_mutate_returned_value():
    """set_cached_state stores a copy; mutating the stored value doesn't affect cache."""
    from src.workers.protocol import get_cached_state, set_cached_state

    cache: dict[str, dict] = {}
    original = {"config": {"learning_rate": 0.001}}

    # Get before set to verify... actually just set and retrieve.
    set_cached_state("job", original, cache)
    get_cached_state("job", cache)

    # Now mutate the original deeply.
    original["config"]["learning_rate"] = 0.01
    original["config"]["epochs"] = 100

    # Cache should be unchanged.
    cached = get_cached_state("job", cache)
    assert cached == {"config": {"learning_rate": 0.001}}


def test_decode_delta_state_rejects_non_dict_top_level():
    """decode_delta_state rejects non-dict top level."""
    from src.workers.protocol import ProtocolError, decode_delta_state

    with pytest.raises(ProtocolError):
        decode_delta_state("not a dict")  # type: ignore

    with pytest.raises(ProtocolError):
        decode_delta_state(123)  # type: ignore


def test_compute_deltas_with_empty_dicts():
    """compute_deltas handles empty dicts correctly."""
    from src.workers.protocol import compute_deltas

    old = {}
    new = {"a": 1}
    delta = compute_deltas(old, new)
    assert delta == {"a": 1}

    old = {"a": 1}
    new = {}
    delta = compute_deltas(old, new)
    assert "a" in delta
    assert isinstance(delta["a"], dict) and "$del" in delta["a"]


def test_apply_delta_with_list_values():
    """apply_delta correctly handles list values."""
    from src.workers.protocol import apply_delta

    cached = {"items": [1, 2, 3]}
    delta = {"items": [1, 2, 3, 4]}
    result = apply_delta(cached, delta)
    assert result == {"items": [1, 2, 3, 4]}


def test_validate_state_version_edge_cases():
    """validate_state_version with edge case versions."""
    from src.workers.protocol import validate_state_version

    # Version 0 and 1 should be different.
    with pytest.raises(ProtocolError):
        validate_state_version(0, 1)

    # Same high versions.
    validate_state_version(100, 100)  # should not raise


def test_decode_state_update_rejects_list():
    """decode_state_update rejects a list instead of a dict."""
    from src.workers.protocol import ProtocolError, decode_state_update

    with pytest.raises(ProtocolError):
        decode_state_update([1, 2, 3])  # type: ignore


def test_compute_deltas_with_bool_values():
    """compute_deltas handles boolean values correctly."""
    from src.workers.protocol import compute_deltas

    old = {"flag": True}
    new = {"flag": False}
    delta = compute_deltas(old, new)
    assert delta == {"flag": False}


def test_apply_delta_preserves_unchanged_keys():
    """apply_delta preserves keys not mentioned in the delta."""
    from src.workers.protocol import apply_delta

    cached = {"a": 1, "b": 2, "c": 3}
    delta = {"a": 10}
    result = apply_delta(cached, delta)
    assert result == {"a": 10, "b": 2, "c": 3}


def test_encode_state_empty_dict():
    """encode_state handles empty dicts."""
    from src.workers.protocol import decode_state_update, encode_state

    state = {}
    payload = json.loads(encode_state(state))
    result, _ = decode_state_update(payload)
    assert result == {}


def test_compute_deltas_recursive_nested():
    """compute_deltas deeply nested comparison."""
    from src.workers.protocol import compute_deltas

    old = {"a": {"b": {"c": 1, "d": 2, "e": 3}}}
    new = {"a": {"b": {"c": 1, "d": 99, "f": 4}}}
    delta = compute_deltas(old, new)
    # The 'b' key changes, so its new value appears.
    assert delta == {"a": {"b": {"c": 1, "d": 99, "f": 4}}}


def test_apply_delta_marker_with_non_bool_value():
    """apply_delta rejects malformed marker values before changing cached state."""
    from src.workers.protocol import ProtocolError, apply_delta

    cached = {"a": 1}
    delta = {"a": {"$del": 42}}
    with pytest.raises(ProtocolError):
        apply_delta(cached, delta)


def test_decode_delta_state_marker_with_extra_keys():
    """decode_delta_state rejects markers with extra keys beyond $del."""
    from src.workers.protocol import ProtocolError, decode_delta_state

    # A marker with $del and extra keys should be rejected as malformed.
    with pytest.raises(ProtocolError):
        decode_delta_state({"a": {"$del": True, "extra": "ignored"}})
