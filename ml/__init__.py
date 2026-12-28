from __future__ import annotations

from shared.alias_modules import install_canonical_module_aliases

CANON_ML_ALIAS_NAMESPACE = True
_ALIAS_MAP = {"dataset_builder": "learning.trainer", "event_store": "learning.replay", "policy_promotion_guard": "learning.policy_update", "policy_rollout_manager": "learning.rollout", "rollout_manager": "learning.rollout"}
_PUBLIC_ATTRS = {"DatasetBuilder": ("learning.trainer", "DatasetBuilder"), "DatasetSnapshot": ("learning.trainer", "DatasetSnapshot"), "EvaluationResult": ("learning.policy_update", "EvaluationResult"), "EvaluationSnapshot": ("learning.policy_update", "EvaluationSnapshot"), "Event": ("learning.replay", "Event"), "EventStore": ("learning.replay", "EventStore"), "OfflineEventStore": ("learning.replay", "OfflineEventStore"), "PolicyPromotionGuard": ("learning.policy_update", "PolicyPromotionGuard"), "PolicyRollout": ("learning.rollout", "PolicyRollout"), "PolicyRolloutManager": ("learning.rollout", "PolicyRolloutManager"), "PromotionBlocked": ("learning.policy_update", "PromotionBlocked"), "PromotionDecision": ("learning.policy_update", "PromotionDecision"), "RolloutGuardViolation": ("learning.rollout", "RolloutGuardViolation"), "RolloutManager": ("learning.rollout", "RolloutManager"), "RolloutState": ("learning.rollout", "RolloutState"), "RuntimeEventStoreAdapter": ("learning.replay", "RuntimeEventStoreAdapter")}
__getattr__ = install_canonical_module_aliases(__name__, _ALIAS_MAP, _PUBLIC_ATTRS)
__all__ = ["CANON_ML_ALIAS_NAMESPACE", *_PUBLIC_ATTRS]
