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


def test_booking_delivery_read_contract_and_owner_view_have_single_implementation():
    import ast
    import inspect

    from adapters.api.fastapi import business_workspace_commercial_routes as routes
    from application.business_flows import bookings, event_notifications, owner_booking_journey
    from core.ux import unified_messenger_menu
    from runtime.handler_impl.domains import business_flow_ops

    # Calendar replay is a dependency of delivery eligibility, never its caller.
    source = ast.parse(inspect.getsource(bookings))
    assert all(not (isinstance(node, ast.ImportFrom) and any(
        name.name == "event_notifications" for name in node.names)) for node in ast.walk(source))
    for name in ("booking_message_identity", "native_reminder_job", "accepted_reminder_receipt",
                 "linked_delivery_routes", "validate_approved_reminder", "booking_reminder_review"):
        assert not hasattr(bookings, name)
        assert getattr(event_notifications, name).__module__ == event_notifications.__name__
    assert not hasattr(bookings, "private_booking_plain_reply")
    assert business_flow_ops.booking_ui is unified_messenger_menu
    assert "booking_delivery.participant_delivery_target(" in inspect.getsource(business_flow_ops._participant_send)
    assert "service_operations_view(" in inspect.getsource(routes.register_business_workspace_commercial_routes)
    assert owner_booking_journey.service_operations_view.__module__ == owner_booking_journey.__name__
