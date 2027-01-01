"""Authenticated command verification consumes the existing durable read owners."""
from pathlib import Path

from tools.canon_audit.import_graph import build_import_graph


def test_read_owners_do_not_import_authenticated_command():
    root = Path(__file__).resolve().parents[2]
    owner_paths = (
        "application/organization",
        "application/lead",
        "application/expense.py",
        "application/business_flows/projection.py",
        "core/growth/strategy/plan_manifest.py",
    )
    auth = "application.decisioning.authenticated_command"
    assert not [edge for edge in build_import_graph(root, include_paths=owner_paths) if edge.target == auth]


def test_authority_and_growth_read_owners_are_canonical_objects():
    from application.decisioning import authenticated_command
    from application.organization import projector, registry
    from core.growth.strategy import plan_manifest

    assert registry.active_businesses is projector.active_businesses
    assert authenticated_command.durable_experiment_owner is projector.durable_experiment_owner
    assert authenticated_command.saved_growth_advisory is plan_manifest.saved_growth_advisory
    assert authenticated_command.mature_work_binding is plan_manifest.mature_work_binding
    assert projector.durable_experiment_owner.__module__ == projector.__name__
    assert plan_manifest.mature_work_binding.__module__ == plan_manifest.__name__


def test_cost_verifier_uses_fixed_internal_composition_without_reverse_import():
    root = Path(__file__).resolve().parents[2]
    auth = "application.decisioning.authenticated_command"
    assert not [edge for edge in build_import_graph(root, include_paths=("application/decisioning/authenticated_command.py",))
                if edge.source == auth and edge.target == "runtime.executor_api_support"]

    from runtime.executor import RuntimeExecutor
    from runtime.executor_api_support import read_historical_order_cost_binding

    assert RuntimeExecutor._read_historical_order_cost_binding is read_historical_order_cost_binding


def test_cost_verifier_does_not_read_absent_denied_or_foreign_binding(monkeypatch):
    import json

    from application.decisioning import authenticated_command
    from application.expense import cost_digest
    from contracts.action_budget import ORDER_COST_CATEGORIES

    scope = dict(tenant_id="t", business_id="b", order_id="o")
    foreign = dict(scope, business_id="foreign")
    request = dict(order_id="o", anchor=cost_digest(foreign), expected_statement_id=None,
                   costs=dict.fromkeys(ORDER_COST_CATEGORIES), confirmed=True)
    body = dict(op="order_cost_statement", channel="web", arg=json.dumps(request))
    monkeypatch.setattr(authenticated_command, "durable_experiment_owner", lambda *args: False)
    calls = []

    def read_binding(store, **coordinates):
        calls.append(coordinates)
        return foreign

    args = (object(), "t", "b", "actor", body, {})
    assert not authenticated_command.verify_owner_cost_statement(*args, binding_reader=read_binding)
    assert not calls
    monkeypatch.setattr(authenticated_command, "durable_experiment_owner", lambda *args: True)
    assert not authenticated_command.verify_owner_cost_statement(*args, binding_reader=None)
    assert not calls
    assert not authenticated_command.verify_owner_cost_statement(*args, binding_reader=read_binding)
    assert calls == [scope]
