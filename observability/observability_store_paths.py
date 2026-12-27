from __future__ import annotations

CANON_COMPAT_SHIM = True

import os
from pathlib import Path

from boot.bootstrap_config_surface import BootstrapConfigSurface
from runtime.service_names import RuntimeServiceName

CANON_OBSERVABILITY_STORE_PATHS = True


def _base_observability_dir(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    if config_surface is not None:
        return config_surface.observability_data_dir
    explicit = os.getenv("BUSINESAIOS_OBSERVABILITY_DATA_DIR", "").strip()
    if explicit:
        return Path(explicit)
    return Path(os.getenv("DATA_DIR", "data")) / RuntimeServiceName.OBSERVABILITY


def _configured_path(config_surface, attribute, override, filename):
    if config_surface is not None:
        return getattr(config_surface, attribute)
    explicit = os.getenv(override, "").strip()
    return Path(explicit) if explicit else _base_observability_dir() / filename


def action_audit_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "action_audit_log_path", "BUSINESAIOS_ACTION_AUDIT_LOG_PATH", "action_audit_log.json")

def decision_audit_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "decision_audit_log_path", "BUSINESAIOS_DECISION_AUDIT_LOG_PATH", "decision_audit_log.json")

def execution_trace_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "execution_trace_store_path", "BUSINESAIOS_EXECUTION_TRACE_STORE_PATH", "execution_trace.jsonl")

def decision_trace_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "decision_trace_store_path", "BUSINESAIOS_DECISION_TRACE_STORE_PATH", "decision_trace.jsonl")

def runtime_effect_trace_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "runtime_effect_trace_store_path", "BUSINESAIOS_RUNTIME_EFFECT_TRACE_STORE_PATH", "runtime_effect_trace.jsonl")

def incident_signal_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "incident_signal_store_path", "BUSINESAIOS_INCIDENT_SIGNAL_STORE_PATH", "incident_signals.json")

def telemetry_event_store_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "telemetry_event_store_path", "BUSINESAIOS_TELEMETRY_EVENT_STORE_PATH", "telemetry_events.sqlite3")

def observability_export_dir(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    return _configured_path(config_surface, "observability_export_dir", "BUSINESAIOS_OBSERVABILITY_EXPORT_DIR", "exports")

def observability_export_catalog_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path:
    if config_surface is not None:
        return config_surface.observability_export_catalog_path
    explicit = os.getenv("BUSINESAIOS_OBSERVABILITY_EXPORT_CATALOG_PATH", "").strip()
    if explicit:
        return Path(explicit)
    return observability_export_dir(config_surface=None) / "bundle_catalog.json"


__all__ = [
    "CANON_OBSERVABILITY_STORE_PATHS",
    "action_audit_path",
    "decision_audit_path",
    "execution_trace_path",
    "decision_trace_path",
    "runtime_effect_trace_path",
    "incident_signal_path",
    "telemetry_event_store_path",
    "observability_export_dir",
    "observability_export_catalog_path",
]
