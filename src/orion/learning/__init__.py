"""Learning pipeline for Orion Evolution."""

from orion.learning.builder import BUILDER_VERSION, build_dataset
from orion.learning.connector import MockTrainerConnector, TrainerConnector
from orion.learning.connector_real import (
    RealTrainerConnector,
    TrainerCancelledError,
    TrainerConfigError,
    TrainerConnectorError,
    TrainerResponseError,
    TrainerTimeoutError,
    TrainerTransportError,
    TrainerUnavailableError,
)
from orion.learning.evaluator import (
    EvaluationCallError,
    EvaluationCancelledError,
    EvaluationDataError,
    EvaluationError,
    EvaluationUnavailableError,
    HeldOutEvaluator,
)
from orion.learning.manager import LearningManager
from orion.learning.models import (
    DatasetVersion,
    EvaluationResult,
    PromotionRecord,
    PromotionStatus,
    TrainingRun,
    TrainingStatus,
)
from orion.learning.store import LearningState, LearningStateError, LearningStore

__all__ = [
    "BUILDER_VERSION",
    "DatasetVersion",
    "EvaluationCallError",
    "EvaluationCancelledError",
    "EvaluationDataError",
    "EvaluationError",
    "EvaluationResult",
    "EvaluationUnavailableError",
    "HeldOutEvaluator",
    "LearningManager",
    "LearningState",
    "LearningStateError",
    "LearningStore",
    "MockTrainerConnector",
    "PromotionRecord",
    "PromotionStatus",
    "RealTrainerConnector",
    "TrainerCancelledError",
    "TrainerConfigError",
    "TrainerConnector",
    "TrainerConnectorError",
    "TrainerResponseError",
    "TrainerTimeoutError",
    "TrainerTransportError",
    "TrainerUnavailableError",
    "TrainingRun",
    "TrainingStatus",
    "build_dataset",
]
# Aliases
EvolutionManager = LearningManager
LearningEngine = LearningManager
