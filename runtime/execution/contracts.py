from __future__ import annotations

from runtime.execution.executor_state import RuntimeExecutorPort

RUNTIME_EXECUTOR_CONTRACT_VERSION = "REC-CONTRACT-V1"


def is_canonical_runtime_executor(candidate: object) -> bool:
    """Exact type check for layers that must not import the executor themselves."""
    from runtime.executor import RuntimeExecutor

    return isinstance(candidate, RuntimeExecutor)


__all__ = ["RuntimeExecutorPort", "is_canonical_runtime_executor", "RUNTIME_EXECUTOR_CONTRACT_VERSION"]
