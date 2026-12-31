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
