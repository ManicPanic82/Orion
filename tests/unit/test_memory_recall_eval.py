"""Labelled recall evaluation: hybrid retrieval should not lose to FTS5 alone."""

from __future__ import annotations

from pathlib import Path

from orion.memory.manager import MemoryManager
from orion.memory.store import MemoryStore

_MEMORIES = (
    "My desktop workstation uses a GTX 1660 graphics card.",
    "The project budget review is due on Friday.",
    "I prefer dark mode in my code editor.",
    "The backup drive is mounted at D: on the workstation.",
    "My laptop is a ThinkPad with 32 GB of RAM.",
    "The kitchen lights are controlled by Home Assistant.",
)

# (query, exact content of the one relevant memory)
_LABELLED_QUERIES = (
    ("gtx1660 gpu", _MEMORIES[0]),
    ("editor theme preference", _MEMORIES[2]),
    ("where is the backup disk mounted", _MEMORIES[3]),
    ("thinkpad memory", _MEMORIES[4]),
)


def _recall_at(ids: list[str], relevant: str, k: int = 3) -> float:
    return 1.0 if relevant in ids[:k] else 0.0


def _precision_at(ids: list[str], relevant: str, k: int = 3) -> float:
    # k is the denominator: a short result list is not rewarded for padding.
    return (1.0 if relevant in ids[:k] else 0.0) / k


def evaluation_metrics(manager: MemoryManager) -> dict[str, float]:
    """Return lexical/hybrid recall and precision on the labelled queries."""
    ids = {content: manager.create_memory(content).memory_id for content in _MEMORIES}
    lexical_recall: list[float] = []
    hybrid_recall: list[float] = []
    lexical_precision: list[float] = []
    hybrid_precision: list[float] = []
    for query, relevant_content in _LABELLED_QUERIES:
        relevant_id = ids[relevant_content]
        lexical = [
            record.memory_id
            for record, _score in manager.store.search_ranked(query, limit=3, exclude_secret=True)
            if manager._eligible(record)
        ]
        hybrid = [record.memory_id for record in manager.search_hybrid(query, limit=3)]
        lexical_recall.append(_recall_at(lexical, relevant_id))
        hybrid_recall.append(_recall_at(hybrid, relevant_id))
        lexical_precision.append(_precision_at(lexical, relevant_id))
        hybrid_precision.append(_precision_at(hybrid, relevant_id))
    count = len(_LABELLED_QUERIES)
    return {
        "lexical_recall@3": sum(lexical_recall) / count,
        "hybrid_recall@3": sum(hybrid_recall) / count,
        "lexical_precision@3": sum(lexical_precision) / count,
        "hybrid_precision@3": sum(hybrid_precision) / count,
    }


def test_hybrid_recall_matches_or_beats_lexical_recall(tmp_path: Path) -> None:
    manager = MemoryManager(MemoryStore(tmp_path / "memory.db"))
    metrics = evaluation_metrics(manager)

    assert metrics["hybrid_recall@3"] >= metrics["lexical_recall@3"], metrics
    assert metrics["hybrid_recall@3"] >= 0.75, metrics
    assert metrics["hybrid_precision@3"] >= metrics["lexical_precision@3"], metrics
