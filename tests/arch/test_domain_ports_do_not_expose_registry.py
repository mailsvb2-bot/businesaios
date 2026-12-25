import inspect

from runtime.domain_ports import DecisionExecutionPort, ObservabilityPort


def test_decision_execution_port_does_not_expose_registry() -> None:
    signature = inspect.signature(DecisionExecutionPort)
    assert set(signature.parameters.keys()) == {"decision_core"}


def test_observability_port_does_not_expose_registry() -> None:
    signature = inspect.signature(ObservabilityPort)
    assert set(signature.parameters.keys()) == {"observability"}


def test_app_scope_keeps_existing_owner_and_cannot_rebind() -> None:
    from contextlib import nullcontext

    import pytest

    class Owner:
        def execute(self, envelope):
            return envelope

    original = DecisionExecutionPort(Owner())
    bound = original.scoped(nullcontext)
    assert bound.execution_owner is original.execution_owner
    assert inspect.signature(DecisionExecutionPort).parameters.keys() == {'decision_core'}
    with pytest.raises(RuntimeError, match='decision_execution_scope_invalid'):
        bound.scoped(nullcontext)
