from __future__ import annotations

import pytest

from orion.memory.embeddings import OpenAICompatibleEmbeddingProvider


def test_local_embedding_provider_normalises_openai_response() -> None:
    calls = []

    def transport(url, payload, timeout):
        calls.append((url, payload, timeout))
        return {"data": [{"embedding": [3.0, 4.0]}]}

    provider = OpenAICompatibleEmbeddingProvider(
        "http://127.0.0.1:11434/v1", "nomic-embed-text", 2, transport=transport
    )
    vector = provider.embed("private memory text")
    assert vector == pytest.approx((0.6, 0.8))
    assert calls[0][0] == "http://127.0.0.1:11434/v1/embeddings"
    assert calls[0][1] == {"model": "nomic-embed-text", "input": "private memory text"}


def test_local_embedding_provider_accepts_direct_embedding_response() -> None:
    provider = OpenAICompatibleEmbeddingProvider(
        "http://localhost:11434/v1",
        "test-model",
        3,
        transport=lambda *_: {"embedding": [1, 0, 0]},
    )
    assert provider.embed("test") == pytest.approx((1, 0, 0))


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://example.com/v1",
        "http://192.168.1.10:11434/v1",
        "http://user:password@127.0.0.1:11434/v1",
    ],
)
def test_embedding_provider_rejects_non_loopback_or_credentialed_endpoint(endpoint) -> None:
    with pytest.raises(ValueError):
        OpenAICompatibleEmbeddingProvider(endpoint, "model", 2)


def test_embedding_provider_rejects_wrong_dimension_nonfinite_and_zero_vectors() -> None:
    provider = OpenAICompatibleEmbeddingProvider(
        "http://127.0.0.1:11434/v1", "model", 2,
        transport=lambda *_: {"embedding": [1.0]},
    )
    with pytest.raises(ValueError, match="dimension"):
        provider.embed("test")

    provider._transport = lambda *_: {"embedding": [float("nan"), 1.0]}
    with pytest.raises(ValueError, match="finite"):
        provider.embed("test")

    provider._transport = lambda *_: {"embedding": [0.0, 0.0]}
    with pytest.raises(ValueError, match="zero vector"):
        provider.embed("test")


def test_embedding_store_namespace_changes_with_model_or_dimension() -> None:
    first = OpenAICompatibleEmbeddingProvider(
        "http://127.0.0.1:11434/v1", "model-a", 2, transport=lambda *_: {"embedding": [1, 0]}
    )
    second = OpenAICompatibleEmbeddingProvider(
        "http://127.0.0.1:11434/v1", "model-b", 2, transport=lambda *_: {"embedding": [1, 0]}
    )
    third = OpenAICompatibleEmbeddingProvider(
        "http://127.0.0.1:11434/v1", "model-a", 3, transport=lambda *_: {"embedding": [1, 0, 0]}
    )
    assert len({first.name, second.name, third.name}) == 3


def test_memory_remains_usable_when_optional_embedding_runtime_is_offline(tmp_path) -> None:
    from orion.memory.manager import MemoryManager
    from orion.memory.store import MemoryStore

    class OfflineEmbedder:
        name = "offline-local-embedder"
        dimension = 2

        def embed(self, text: str) -> tuple[float, ...]:
            raise RuntimeError("embedding endpoint unavailable")

    manager = MemoryManager(MemoryStore(tmp_path / "offline.db"), embedder=OfflineEmbedder())
    record = manager.create_memory("Orion stores local memory in SQLite")
    assert manager.get(record.memory_id) is not None
    recalled = manager.search_hybrid("Orion local memory")
    assert [item.memory_id for item in recalled] == [record.memory_id]
    assert manager.embedding_status["available"] is False
    assert "endpoint unavailable" in manager.embedding_status["last_error"]


def test_incremental_reembedding_reports_provider_failure(tmp_path) -> None:
    from orion.memory.manager import MemoryManager
    from orion.memory.store import MemoryStore

    class OfflineEmbedder:
        name = "offline-local-embedder"
        dimension = 2

        def embed(self, text: str) -> tuple[float, ...]:
            raise RuntimeError("model is not loaded")

    store = MemoryStore(tmp_path / "offline-reembed.db")
    MemoryManager(store).create_memory("existing fact")
    manager = MemoryManager(store, embedder=OfflineEmbedder())
    with pytest.raises(RuntimeError, match="model is not loaded"):
        manager.reembed_missing()
    assert manager.embedding_status["available"] is False
