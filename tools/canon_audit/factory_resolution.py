from __future__ import annotations

from tools.canon_audit.constructor_flow import ConstructorEdge
from tools.canon_audit.contracts import ArchitectureViolation

MARKERS = ("factory", "builder", "provider", "registry", "container", "resolver", "service_locator")


def scan_factory_resolution_risks(constructor_edges: list[ConstructorEdge]) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    for edge in constructor_edges:
        module, _, symbol = edge.target_ref.rpartition(":")
        # A match in a scope name alone does not establish a factory invocation.
        # Keep every candidate visible and scored, but report the strongest evidence.
        for basis, value in (("symbol", symbol), ("module", module), ("caller_scope", edge.caller_scope)):
            if any(marker in value.lower() for marker in MARKERS):
                violations.append(ArchitectureViolation(
                    "CANON_FACTORY_RESOLUTION_RISK",
                    f"Name match ({basis}): {edge.caller_module}:{edge.caller_scope} -> {edge.target_ref}",
                    edge.caller_module,
                    match_basis=basis,
                ))
                break
    return violations
