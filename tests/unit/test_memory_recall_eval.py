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


def test_hybrid_recall_matches_or_beats_lexical_recall(tmp_path: Path) -> None:
    manager = MemoryManager(MemoryStore(tmp_path / "memory.db"))
    ids = {content: manager.create_memory(content).memory_id for content in _MEMORIES}

    lexical_scores: list[float] = []
    hybrid_scores: list[float] = []
    for query, relevant_content in _LABELLED_QUERIES:
        relevant_id = ids[relevant_content]
        lexical = [
            record.memory_id
            for record, _score in manager.store.search_ranked(query, limit=3, exclude_secret=True)
            if manager._eligible(record)
        ]
        hybrid = [record.memory_id for record in manager.search_hybrid(query, limit=3)]
        lexical_scores.append(_recall_at(lexical, relevant_id))
        hybrid_scores.append(_recall_at(hybrid, relevant_id))

    lexical_recall = sum(lexical_scores) / len(lexical_scores)
    hybrid_recall = sum(hybrid_scores) / len(hybrid_scores)

    assert hybrid_recall >= lexical_recall, (lexical_recall, hybrid_recall)
    assert hybrid_recall >= 0.75, hybrid_recall
