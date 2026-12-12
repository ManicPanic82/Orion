"""Tests for gaming/visual interaction."""

from __future__ import annotations

from orion.gaming import GamingManager


def test_capture_lifecycle() -> None:
    mgr = GamingManager()
    assert mgr.capture_state.value == "off"
    mgr.start_capture("Game.exe")
    assert mgr.capture_state.value == "active"
    mgr.stop_capture()
    assert mgr.capture_state.value == "stopped"


def test_action_blocked_when_not_selected() -> None:
    mgr = GamingManager()
    mgr.start_capture("Game.exe")
    mgr.set_foreground("Other.exe")
    from orion.gaming.models import GamingAction

    action = mgr.fire_action(GamingAction(keys=["a"]))
    assert action is not None
    assert mgr.is_action_allowed() is False


def test_action_rate_limit() -> None:
    mgr = GamingManager()
    mgr.start_capture("Game.exe")
    mgr.set_foreground("Game.exe")
    # Fire once
    from orion.gaming.models import GamingAction

    mgr.fire_action(GamingAction(keys=["a"]))
    assert mgr.is_action_allowed() is False


def test_episode_recording() -> None:
    mgr = GamingManager()
    ep = mgr.create_episode(task_id="t1")
    mgr.finish_episode(ep.episode_id, success_metrics={"score": 10}, reward=0.5)
    got = mgr.get_episode(ep.episode_id)
    assert got.reward == 0.5
    assert got.ended_at is not None

def test_observations_and_actions_are_recorded_in_the_episode() -> None:
    from orion.gaming.models import GamingAction, VisualObservation

    mgr = GamingManager()
    mgr.start_capture("Game.exe")
    mgr.set_foreground("Game.exe")
    episode = mgr.create_episode(task_id="t1")
    observation = mgr.record_observation(
        VisualObservation(window_handle="Game.exe"), episode_id=episode.episode_id
    )
    action = GamingAction(keys=["a"], episode_id=episode.episode_id)
    mgr.fire_action(action)
    assert episode.observations == [observation]
    assert episode.actions == [action]


def test_episode_converts_to_an_honest_experience_record() -> None:
    from orion.experience import OutcomeClass, PrivacyState, QualityState
    from orion.gaming.models import GamingEpisode

    episode = GamingEpisode(task_id="t1")
    experience = episode.as_experience()
    assert experience.outcome is OutcomeClass.INCONCLUSIVE
    assert experience.eligible_for_training is False
    assert experience.privacy_state is PrivacyState.PENDING
    assert experience.quality_state is QualityState.PENDING
    assert experience.scope == "gaming"

    # A reward is not proof of success.
    episode.reward = 100.0
    assert episode.as_experience().outcome is OutcomeClass.INCONCLUSIVE

    episode.success_metrics = {"success": True, "score": 10}
    experience = episode.as_experience()
    assert experience.outcome is OutcomeClass.SUCCESS
    assert experience.metadata["reward"] == 100.0
    assert experience.metadata["success_metrics"]["score"] == 10
