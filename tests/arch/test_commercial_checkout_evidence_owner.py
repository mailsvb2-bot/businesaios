"""Consumers of immutable checkout evidence use the canonical paid read model."""
from pathlib import Path

from application.commerce import phase18_commercial_access as access
from application.commerce import phase18_commercial_checkout as checkout
from application.commerce import phase18_commercial_context as context
from tools.canon_audit.import_graph import build_import_graph, detect_cycles, internal_import_edges


def test_checkout_single_fact_contract_and_acyclic_evidence():
    root = Path(__file__).resolve().parents[2]
    edges = internal_import_edges(build_import_graph(root, include_paths=('application/commerce',)))
    checkout_name, access_name = checkout.__name__, access.__name__
    assert not any(checkout_name in c for c in detect_cycles(edges))
    assert not any(e.source == access_name and e.target == checkout_name for e in edges)
    assert checkout.CommercialCheckout is access.CommercialCheckout
    assert checkout.read_saved_commercial_checkout is access.read_saved_commercial_checkout
    assert checkout._SOURCE == access._CHECKOUT_SOURCE and checkout._FACT == access._CHECKOUT_FACT
    assert checkout._secure_url is access._secure_url is context._secure_url
