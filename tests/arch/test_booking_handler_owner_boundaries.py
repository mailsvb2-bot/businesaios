"""Private booking authority belongs to the bookings owner, not a partner adapter."""
from pathlib import Path

from tools.canon_audit.checks import check_import_cycles
from tools.canon_audit.import_graph import build_import_graph


def test_booking_referral_handler_imports_are_acyclic():
    root = Path(__file__).resolve().parents[2]
    domain = "runtime/handler_impl/domains"
    core = "runtime/handler_impl/core"
    edges = build_import_graph(root, include_paths=(domain, core))
    partner = "runtime.handler_impl.domains.partner_ops"
    catalog = "runtime.handler_impl.domains.business_catalog_ops"
    assert not [edge for edge in edges if edge.source == partner and edge.target == catalog]
    assert not check_import_cycles(edges)


def test_referral_uses_injected_canonical_booking_identity():
    import inspect

    from runtime.handler_impl.domains import business_catalog_ops, partner_ops

    assert "private_booking_customer" in inspect.signature(partner_ops.partner_referral_landing).parameters
    assert "bk.resolve_private_booking_customer(" in inspect.getsource(business_catalog_ops.private_booking_customer)
