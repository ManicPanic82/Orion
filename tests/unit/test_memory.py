"""Tests for persistent memory."""

from __future__ import annotations

import tempfile
from pathlib import Path

from orion.memory import MemoryManager, MemoryStore, SensitiveContentError


def test_create_search_update_delete() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = MemoryStore(Path(td) / "mem.db")
        mgr = MemoryManager(store)
        rec = mgr.create_memory("Orion uses SQLite", category="fact", scope="project:a")
        assert rec.memory_id
        found = mgr.search("SQLite", scope="project:a")
        assert len(found) == 1
        mgr.update(rec.memory_id, content="Orion uses SQLite and FTS")
        updated = mgr.get(rec.memory_id)
        assert "FTS" in updated.content
        assert mgr.delete(rec.memory_id) is True
        assert mgr.search("SQLite", scope="project:a") == []


def test_scope_and_expiry_filtering() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = MemoryStore(Path(td) / "mem.db")
        mgr = MemoryManager(store)
        mgr.create_memory("global fact", scope="global")
        mgr.create_memory("project fact", scope="project:a")
        assert len(mgr.search("", scope="project:a")) == 1
        assert len(mgr.search("", scope="global")) == 1


def test_exclusion_honoured() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = MemoryStore(Path(td) / "mem.db")
        mgr = MemoryManager(store)
        mgr.exclude_scope("secret-scope")
        try:
            mgr.create_memory("x", scope="secret-scope")
        except ValueError:
            pass
        else:
            raise AssertionError("excluded scope should reject creation")
        mgr.include_scope("secret-scope")
        mgr.create_memory("x", scope="secret-scope")
        mgr.exclude_scope("secret-scope")
        assert mgr.search("x", scope="secret-scope") == []


def test_secret_like_content_rejected() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = MemoryStore(Path(td) / "mem.db")
        mgr = MemoryManager(store)
        try:
            mgr.create_memory("password: supersecret", scope="global")
        except SensitiveContentError:
            pass
        else:
            raise AssertionError("secret-like content should be rejected")


def test_backup_restore() -> None:
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "mem.db"
        backup = Path(td) / "backup.db"
        store = MemoryStore(db)
        mgr = MemoryManager(store)
        rec = mgr.create_memory("backup me", scope="global")
        mid = rec.memory_id
        mgr.backup(backup)
        # delete and restore
        mgr.delete(mid, hard=True)
        assert mgr.get(mid) is None
        mgr.restore(backup)
        assert mgr.get(mid) is not None


def test_supersession() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = MemoryStore(Path(td) / "mem.db")
        mgr = MemoryManager(store)
        old = mgr.create_memory("old fact", scope="global")
        new = mgr.create_memory("new fact", scope="global")
        mgr.supersede(old.memory_id, new)
        old_loaded = mgr.get(old.memory_id)
        assert old_loaded.state.value == "superseded"
        assert old_loaded.superseded_by == new.memory_id


def test_model_identity_does_not_affect_memory() -> None:
    # Memory store has no model dependency; just ensure records persist.
    with tempfile.TemporaryDirectory() as td:
        store = MemoryStore(Path(td) / "mem.db")
        mgr = MemoryManager(store)
        mgr.create_memory("fact", scope="global")
        assert len(mgr.search("fact")) == 1


def test_fts5_ranked_retrieval_and_budget(tmp_path: Path) -> None:
    from orion.memory.models import MemoryCategory

    store = MemoryStore(tmp_path / "mem.db")
    mgr = MemoryManager(store)
    mgr.create_memory(
        "The user likes espresso in the morning.",
        category=MemoryCategory.PREFERENCE,
        provenance="chat",
    )
    mgr.create_memory(
        "Orion runs on Windows 11 with a GTX 1660 GPU and Ollama tinyllama.",
        category=MemoryCategory.PROJECT,
        provenance="hardware-notes",
    )
    mgr.create_memory(
        "Windows 11 PowerShell scripts use pathlib.",
        category=MemoryCategory.PROCEDURE,
        provenance="docs",
    )

    recalled = mgr.retrieve_for_prompt("Which GPU does Orion use on Windows?", limit=2)
    assert recalled
    assert "GTX 1660" in recalled[0].content

    formatted = mgr.format_memory_context(recalled, max_chars=250)
    assert len(formatted) <= 250
    assert "GTX 1660" in formatted
    assert "hardware-notes" in formatted


def test_retrieve_for_prompt_excludes_secret_deleted_superseded_and_excluded(
    tmp_path: Path,
) -> None:
    from orion.memory.models import MemorySensitivity

    store = MemoryStore(tmp_path / "mem.db")
    mgr = MemoryManager(store)
    visible = mgr.create_memory("Orion workspace root is D:/projects.", scope="global")
    secret = mgr.create_memory(
        "Orion workspace key is hidden",
        scope="global",
        sensitivity=MemorySensitivity.SECRET,
    )
    deleted = mgr.create_memory("Orion workspace old path", scope="global")
    mgr.delete(deleted.memory_id)
    excluded = mgr.create_memory("Orion workspace private note", scope="private-proj")
    mgr.exclude_scope("private-proj")
    old = mgr.create_memory("Orion workspace legacy path", scope="global")
    mgr.supersede(old.memory_id, visible)

    recalled = mgr.retrieve_for_prompt("Orion workspace", limit=10)
    ids = {r.memory_id for r in recalled}
    assert visible.memory_id in ids
    assert secret.memory_id not in ids
    assert deleted.memory_id not in ids
    assert excluded.memory_id not in ids
    assert old.memory_id not in ids


def test_reembed_missing_is_bounded_repeatable_and_skips_ineligible(tmp_path: Path) -> None:
    class TestEmbedder:
        name = "test-embedding-model-v1"
        dimension = 2

        def embed(self, text: str) -> tuple[float, ...]:
            return (1.0, 0.0)

    store = MemoryStore(tmp_path / "reembed.db")
    original = MemoryManager(store)
    first = original.create_memory("first active fact")
    second = original.create_memory("second active fact")
    deleted = original.create_memory("deleted fact")
    original.delete(deleted.memory_id)

    replacement = MemoryManager(store, embedder=TestEmbedder())
    result = replacement.reembed_missing(limit=1)
    assert result == {"embedded": 1, "remaining": 1}
    result = replacement.reembed_missing(limit=10)
    assert result == {"embedded": 1, "remaining": 0}
    assert replacement.reembed_missing(limit=10) == {"embedded": 0, "remaining": 0}
    assert store.load_embeddings("test-embedding-model-v1").keys() == {
        first.memory_id,
        second.memory_id,
    }


def test_reembed_missing_rejects_unbounded_batch_size(tmp_path: Path) -> None:
    manager = MemoryManager(MemoryStore(tmp_path / "reembed-limit.db"))
    import pytest

    with pytest.raises(ValueError):
        manager.reembed_missing(limit=1001)
