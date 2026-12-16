"""Compatibility imports for the canonical pure outbound message factory."""
from runtime.messaging.outbound_message import build_outbound_message, resolve_tenant_id

__all__ = ["build_outbound_message", "resolve_tenant_id"]
