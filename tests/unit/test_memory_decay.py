"""Confidence decay for persistent memories."""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from orion.memory import MemoryManager, MemorySensitivity, MemoryState, MemoryStore


def _manager(directory: str) -> tuple[MemoryStore, MemoryManager]:
    store = MemoryStore(Path(directory) / "mem.db")
    return store, MemoryManager(store)


def _age(store: MemoryStore, record, *, days: float, verified_days: float | None = None) -> None:
    reference = datetime.now(UTC) - timedelta(days=days)
    record.created_at = reference.isoformat()
    if verified_days is not None:
        record.verified_at = (datetime.now(UTC) - timedelta(days=verified_days)).isoformat()
    store.save(record)


def test_confidence_halves_every_half_life() -> None:
    with tempfile.TemporaryDirectory() as td:
        store, manager = _manager(td)
        record = manager.create_memory("Orion uses SQLite for durable state")
        _age(store, record, days=10)
        assert manager.decay_confidence(half_life_days=10) == 1
        assert manager.get(record.memory_id).confidence == pytest.approx(0.5, abs=1e-6)


def test_confidence_never_decays_below_the_floor() -> None:
    with tempfile.TemporaryDirectory() as td:
        store, manager = _manager(td)
        record = manager.create_memory("an old preference")
        _age(store, record, days=10_000)
        manager.decay_confidence(half_life_days=10, floor=0.2)
        assert manager.get(record.memory_id).confidence == pytest.approx(0.2)


def test_verification_resets_the_decay_clock() -> None:
    with tempfile.TemporaryDirectory() as td:
        store, manager = _manager(td)
        record = manager.create_memory("recently reconfirmed fact")
        _age(store, record, days=100, verified_days=1)
        manager.decay_confidence(half_life_days=10)
        # One day since verification: 0.5 ** 0.1, not 0.5 ** 10.
        assert manager.get(record.memory_id).confidence == pytest.approx(0.5**0.1, abs=1e-6)


def test_pinned_and_ineligible_memories_are_not_decayed() -> None:
    with tempfile.TemporaryDirectory() as td:
        store, manager = _manager(td)
        pinned = manager.create_memory("pinned fact", metadata={"pinned": True})
        secret = manager.create_memory("secret fact", sensitivity=MemorySensitivity.SECRET)
        superseded = manager.create_memory("superseded fact")
        superseded.state = MemoryState.SUPERSEDED
        store.save(superseded)
        for record in (pinned, secret, superseded):
            _age(store, record, days=500)
        assert manager.decay_confidence(half_life_days=10) == 0
        assert manager.get(pinned.memory_id).confidence == 1.0
        assert manager.get(secret.memory_id).confidence == 1.0
        assert manager.get(superseded.memory_id).confidence == 1.0


def test_unparseable_timestamp_is_left_alone() -> None:
    with tempfile.TemporaryDirectory() as td:
        store, manager = _manager(td)
        record = manager.create_memory("legacy record")
        record.created_at = "not-a-timestamp"
        record.verified_at = None
        store.save(record)
        assert manager.decay_confidence(half_life_days=10) == 0
        assert manager.get(record.memory_id).confidence == 1.0


def test_decay_is_persisted_across_store_reopen() -> None:
    with tempfile.TemporaryDirectory() as td:
        store, manager = _manager(td)
        record = manager.create_memory("durable decay")
        _age(store, record, days=20)
        manager.decay_confidence(half_life_days=10)
        reopened = MemoryManager(MemoryStore(Path(td) / "mem.db"))
        assert reopened.get(record.memory_id).confidence == pytest.approx(0.25, abs=1e-6)


def test_decay_inputs_are_validated() -> None:
    with tempfile.TemporaryDirectory() as td:
        _store, manager = _manager(td)
        with pytest.raises(ValueError):
            manager.decay_confidence(half_life_days=0)
        with pytest.raises(ValueError):
            manager.decay_confidence(floor=1.0)
        with pytest.raises(ValueError):
            manager.decay_confidence(floor=-0.1)
