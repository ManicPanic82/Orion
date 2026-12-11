"""Hybrid memory recall: deterministic embeddings fused with FTS5 ranking."""

from __future__ import annotations

from pathlib import Path

from orion.memory.embeddings import HashedNgramEmbedder, cosine_similarity
from orion.memory.manager import MemoryManager
from orion.memory.models import MemoryCategory, MemoryRecord, MemorySensitivity
from orion.memory.store import MemoryStore


def _manager(tmp_path: Path) -> MemoryManager:
    return MemoryManager(MemoryStore(tmp_path / "memory.db"))


def test_embeddings_are_deterministic_and_related_text_scores_higher() -> None:
    embedder = HashedNgramEmbedder()
    base = embedder.embed("The workstation has a GTX 1660 GPU")
    assert base == embedder.embed("The workstation has a GTX 1660 GPU")

    related = embedder.embed("GTX1660 graphics card in the workstation")
    unrelated = embedder.embed("Cats enjoy sunlight")

    assert cosine_similarity(base, related) > cosine_similarity(base, unrelated)
    assert cosine_similarity(base, ()) == 0.0


def test_hybrid_recall_finds_spelling_variants_fts_misses(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    gpu = manager.create_memory("My desktop PC uses a GTX 1660 graphics card.")
    manager.create_memory("I like strong coffee in the morning.")

    results = manager.search_hybrid("gtx1660 gpu", limit=5)

    assert results
    assert results[0].memory_id == gpu.memory_id


def test_hybrid_recall_respects_excluded_scopes(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    private = manager.create_memory("private workstation note", scope="private")
    manager.create_memory("public workstation note")
    manager.exclude_scope("private")

    results = manager.search_hybrid("workstation note")

    assert all(record.memory_id != private.memory_id for record in results)


def test_hybrid_recall_never_returns_secret_memories(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    secret = MemoryRecord(
        category=MemoryCategory.FACT,
        content="the workstation password is hunter2",
        sensitivity=MemorySensitivity.SECRET,
    )
    manager.store.save(secret)
    manager.create_memory("the workstation is in the office")

    results = manager.search_hybrid("workstation password")

    assert all(record.memory_id != secret.memory_id for record in results)


def test_embeddings_survive_a_store_restart(tmp_path: Path) -> None:
    path = tmp_path / "memory.db"
    manager = MemoryManager(MemoryStore(path))
    record = manager.create_memory("persistent workstation fact")

    reopened = MemoryStore(path)

    assert record.memory_id in reopened.load_embeddings(manager.embedder.name)

def test_consolidate_supersedes_near_duplicates(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    original = manager.create_memory(
        "The workstation uses a GTX 1660 graphics card.", confidence=0.9
    )
    duplicate = manager.create_memory(
        "The workstation uses a GTX 1660 graphics card!", confidence=0.5
    )
    unrelated = manager.create_memory("Cats enjoy sunlight.")

    superseded = manager.consolidate(threshold=0.9)

    assert superseded == 1
    stored = manager.get(duplicate.memory_id)
    assert stored is not None
    assert stored.state.value == "superseded"
    assert stored.superseded_by == original.memory_id
    assert manager.get(original.memory_id).state.value == "active"
    assert manager.get(unrelated.memory_id).state.value == "active"


def test_consolidate_is_a_no_op_without_duplicates(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("The workstation uses a GTX 1660 graphics card.")
    manager.create_memory("Cats enjoy sunlight.")

    assert manager.consolidate() == 0
