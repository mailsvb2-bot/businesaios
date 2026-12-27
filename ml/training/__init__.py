from __future__ import annotations

from shared.alias_modules import install_canonical_module_aliases

CANON_ML_TRAINING_ALIAS_NAMESPACE = True

_ALIAS_MAP = {
    "offline_training": "learning.trainer",
    "online_update": "learning.policy_update",
    "training_jobs": "learning.trainer",
    "validation": "learning.trainer",
}

_PUBLIC_ATTRS = {
    "OfflineTraining": ("learning.trainer", "OfflineTraining"),
    "OnlineUpdate": ("learning.policy_update", "OnlineUpdate"),
    "TrainingJob": ("learning.trainer", "TrainingJob"),
    "TrainingValidation": ("learning.trainer", "TrainingValidation"),
}


__getattr__ = install_canonical_module_aliases(__name__, _ALIAS_MAP, _PUBLIC_ATTRS)


__all__ = ["CANON_ML_TRAINING_ALIAS_NAMESPACE", *sorted(_PUBLIC_ATTRS)]
