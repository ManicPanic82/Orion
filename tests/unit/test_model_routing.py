from __future__ import annotations

from orion.models.routing import ModelCandidate, ModelRouter, RoutingRequest


def test_router_selects_smallest_healthy_capable_model() -> None:
    candidates = [
        ModelCandidate("large", frozenset({"coding"}), 8192, 7000, 90, 0.95),
        ModelCandidate("small", frozenset({"coding"}), 8192, 3000, 120, 0.80),
    ]
    decision = ModelRouter().route(
        RoutingRequest("coding", 1000, 500, available_vram_mb=6000, reserved_vram_mb=512),
        candidates,
    )
    assert decision.selected_profile_id == "small"
    assert decision.rejected["large"]


def test_router_rejects_context_quality_latency_and_unhealthy_models() -> None:
    candidates = [
        ModelCandidate("context", frozenset({"general"}), 512),
        ModelCandidate("quality", frozenset({"general"}), 4096, quality_score=0.4),
        ModelCandidate("slow", frozenset({"general"}), 4096, estimated_latency_ms=500),
        ModelCandidate("offline", frozenset({"general"}), 4096, health_state="disconnected"),
    ]
    decision = ModelRouter().route(
        RoutingRequest("summarization", 1000, 500, latency_budget_ms=100, minimum_quality=0.6),
        candidates,
    )
    assert not decision.is_routable
    assert set(decision.rejected) == {"context", "quality", "slow", "offline"}


def test_router_does_not_pool_vram_between_gpus() -> None:
    candidate = ModelCandidate("too-large", frozenset({"general"}), 8192, 5000)
    decision = ModelRouter().route(
        RoutingRequest("reasoning", 100, 100, available_vram_mb=4096, reserved_vram_mb=512),
        [candidate],
    )
    assert decision.selected_profile_id is None
    assert "VRAM" in decision.rejected["too-large"][0]


def test_router_can_fall_back_to_cpu_without_gpu_memory() -> None:
    candidate = ModelCandidate("cpu", frozenset({"general"}), 8192, 0, device="cpu")
    decision = ModelRouter().route(
        RoutingRequest("summarization", 100, 100, available_vram_mb=0),
        [candidate],
    )
    assert decision.selected_profile_id == "cpu"


def test_router_tie_break_is_deterministic() -> None:
    candidates = [
        ModelCandidate("z", frozenset({"general"}), 2048, 2000, 100, 0.8),
        ModelCandidate("a", frozenset({"general"}), 2048, 2000, 100, 0.8),
    ]
    decision = ModelRouter().route(RoutingRequest("general", 10, 10), candidates)
    assert decision.selected_profile_id == "a"


def test_router_rejects_gpu_profile_without_a_vram_estimate() -> None:
    candidate = ModelCandidate("unknown-vram", frozenset({"general"}), 4096)
    decision = ModelRouter().route(
        RoutingRequest("general", 10, 10, available_vram_mb=6000),
        [candidate],
    )
    assert not decision.is_routable
    assert "no VRAM estimate" in decision.rejected["unknown-vram"][0]


def test_router_prefers_gpu_over_cpu_when_both_are_viable() -> None:
    candidates = [
        ModelCandidate("cpu", frozenset({"general"}), 4096, 0, 20, 0.9, device="cpu"),
        ModelCandidate("gpu", frozenset({"general"}), 4096, 2048, 80, 0.8, device="gpu"),
    ]
    decision = ModelRouter().route(
        RoutingRequest("general", 10, 10, available_vram_mb=4096),
        candidates,
    )
    assert decision.selected_profile_id == "gpu"


def test_router_matches_independent_gpu_budgets_without_pooling_memory() -> None:
    candidates = [
        ModelCandidate(
            "1660-profile", frozenset({"coding"}), 8192, 5000, 80, 0.9,
            device_id="GPU-1660",
        ),
        ModelCandidate(
            "980-profile", frozenset({"coding"}), 8192, 5000, 70, 0.9,
            device_id="GPU-980",
        ),
        ModelCandidate(
            "pooled-profile", frozenset({"coding"}), 8192, 8000, 60, 0.95,
            device_id="GPU-1660",
        ),
    ]
    decision = ModelRouter().route(
        RoutingRequest(
            "coding",
            1000,
            500,
            available_vram_by_device={"GPU-1660": 6144, "GPU-980": 4096},
            reserved_vram_mb=512,
        ),
        candidates,
    )
    assert decision.selected_profile_id == "1660-profile"
    assert "980-profile" in decision.rejected
    assert "pooled-profile" in decision.rejected


def test_router_requires_device_identity_when_using_per_gpu_budgets() -> None:
    candidate = ModelCandidate("unmapped", frozenset({"general"}), 4096, 1024)
    decision = ModelRouter().route(
        RoutingRequest(
            "general",
            10,
            10,
            available_vram_by_device={"GPU-1660": 6144},
        ),
        [candidate],
    )
    assert not decision.is_routable
    assert "device ID" in decision.rejected["unmapped"][0]
