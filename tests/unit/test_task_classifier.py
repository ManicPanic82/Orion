"""Tests for conservative conversation task classification."""
from orion.conversations.task_classifier import classify_task


def test_classifies_coding_requests():
    assert classify_task("Please debug this Python function and fix the bug") == "coding"


def test_classifies_research_requests():
    assert classify_task("Research this topic and provide citations and sources") == "research"


def test_classifies_reasoning_requests():
    assert classify_task("Work through this logic puzzle step by step") == "reasoning"


def test_classifies_summarization_requests():
    assert classify_task("Summarize this report into key points") == "summarization"


def test_ambiguous_prompts_remain_general():
    assert classify_task("What do you think about this?") == "general"


def test_explicit_valid_task_overrides_heuristics():
    assert classify_task("Debug this Python code", explicit_task="research") == "research"


def test_invalid_explicit_task_falls_back_to_detection():
    assert classify_task("Debug this Python code", explicit_task="unknown") == "coding"
