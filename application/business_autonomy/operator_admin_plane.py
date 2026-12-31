from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

CANON_UNIFIED_OPERATOR_ADMIN_PLANE = True


@dataclass(frozen=True)
class FleetHealthCard:
    title: str
    value: int | float | str
    status: str
    detail: str


@dataclass(frozen=True)
class FleetView:
    fleet_cards: tuple[FleetHealthCard, ...]
    business_class_rows: tuple[Mapping[str, Any], ...] = ()
    trust_capability_rows: tuple[Mapping[str, Any], ...] = ()
    approval_bottlenecks: tuple[Mapping[str, Any], ...] = ()
    cross_business_failures: tuple[Mapping[str, Any], ...] = ()
    delayed_outcome_quarantine_rows: tuple[Mapping[str, Any], ...] = ()
    delayed_outcome_action_rows: tuple[Mapping[str, Any], ...] = ()
    distributed_conflict_rows: tuple[Mapping[str, Any], ...] = ()
    export_surface: Mapping[str, Any] = field(default_factory=dict)

    @property
    def distributed_state_conflict_rows(self) -> tuple[Mapping[str, Any], ...]:
        return self.distributed_conflict_rows


# Backward-compatible name for route surfaces; logic remains owned by FleetHealthCard.
FleetCard = FleetHealthCard


class FleetReadModelPort(Protocol):
    def fleet_metrics(self) -> Mapping[str, Any]: ...
    def business_class_view(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]: ...
    def trust_capability_health(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]: ...
    def approval_bottleneck_view(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]: ...
    def cross_business_failures(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]: ...
    def export_links(self) -> Mapping[str, Any]: ...


class _EmptyFleetReadModel:
    def fleet_metrics(self) -> Mapping[str, Any]:
        return {
            'businesses_total': '0',
            'healthy_capabilities': '0',
            'pending_approvals': '0',
            'cross_business_failures': '0',
        }

    def business_class_view(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]:
        return ()

    def trust_capability_health(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]:
        return ()

    def approval_bottleneck_view(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]:
        return ()

    def cross_business_failures(self, *, limit: int = 100) -> Sequence[Mapping[str, Any]]:
        return ()

    def export_links(self) -> Mapping[str, Any]:
        return {'status': 'not_configured', 'honest': True}


class UnifiedOperatorAdminPlane:
    def __init__(self, read_model: FleetReadModelPort | None = None) -> None:
        self._read_model = read_model or _EmptyFleetReadModel()
        self._empty_mode = read_model is None

    def get_fleet_view(self, *, limit: int = 100) -> FleetView:
        metrics = dict(self._read_model.fleet_metrics())
        failures = _int_metric(metrics.get("cross_business_failures"))
        delayed_health = _call_optional_mapping(self._read_model, 'delayed_outcome_health')
        delayed_rows = tuple(_call_optional_sequence(self._read_model, 'delayed_outcome_quarantine_view', limit=limit))
        delayed_action_rows = tuple(_call_optional_sequence(self._read_model, 'delayed_outcome_action_rows', limit=limit))
        conflict_rows = tuple(_call_optional_sequence(self._read_model, 'distributed_state_conflict_rows', limit=limit))
        ledger_available = getattr(self._read_model, 'delayed_outcome_action_ledger_available', lambda: False)()
        conflicts_available = callable(getattr(self._read_model, 'distributed_state_conflict_rows', None))
        delayed_quarantined = int(delayed_health.get('quarantined_total') or delayed_health.get('quarantined') or len(delayed_rows) or 0)
        distributed_conflicts = int(metrics.get('distributed_conflicts') or len(conflict_rows) or 0)
        cards = [
            FleetHealthCard("businesses_total", _metric_value(metrics.get("businesses_total"), empty_mode=self._empty_mode), "ok", "registered businesses"),
            FleetHealthCard("healthy_capabilities", _metric_value(metrics.get("healthy_capabilities"), empty_mode=self._empty_mode), "ok", "capabilities healthy"),
            FleetHealthCard("pending_approvals", _metric_value(metrics.get("pending_approvals"), empty_mode=self._empty_mode), "warning", "human bottlenecks"),
            FleetHealthCard("cross_business_failures", str(failures) if self._empty_mode else failures, "error" if failures else "ok", "shared incidents"),
            FleetHealthCard("Delayed Outcomes", delayed_quarantined, "warning" if delayed_quarantined else "ok", "delayed outcome quarantine"),
            FleetHealthCard("Delayed Outcome Actions", len(delayed_action_rows), "ok" if ledger_available else "unavailable", "recent canonical action ledger entries"),
            FleetHealthCard("Distributed Conflicts", distributed_conflicts, ("warning" if distributed_conflicts else "ok") if conflicts_available else "unavailable", "distributed state conflicts"),
        ]
        return FleetView(
            fleet_cards=tuple(cards),
            business_class_rows=tuple(self._read_model.business_class_view(limit=limit)),
            trust_capability_rows=tuple(self._read_model.trust_capability_health(limit=limit)),
            approval_bottlenecks=tuple(self._read_model.approval_bottleneck_view(limit=limit)),
            cross_business_failures=tuple(self._read_model.cross_business_failures(limit=limit)),
            delayed_outcome_quarantine_rows=delayed_rows or tuple(metrics.get("delayed_outcome_quarantine_rows") or ()),
            delayed_outcome_action_rows=delayed_action_rows,
            distributed_conflict_rows=conflict_rows,
            export_surface=dict(self._read_model.export_links()),
        )


def _metric_value(value: object, *, empty_mode: bool) -> int | str:
    if empty_mode:
        return str(value if value is not None else '0')
    return _int_metric(value)


def _int_metric(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _call_optional_mapping(target: object, method_name: str) -> Mapping[str, Any]:
    method = getattr(target, method_name, None)
    if method is None:
        return {}
    value = method()
    return dict(value or {}) if isinstance(value, Mapping) else {}


def _call_optional_sequence(target: object, method_name: str, *, limit: int) -> Sequence[Mapping[str, Any]]:
    method = getattr(target, method_name, None)
    if method is None:
        return ()
    try:
        value = method(limit=limit)
    except TypeError:
        value = method()
    return tuple(item for item in (value or ()) if isinstance(item, Mapping))



__all__ = [
    "CANON_UNIFIED_OPERATOR_ADMIN_PLANE",
    "FleetCard",
    "FleetHealthCard",
    "FleetReadModelPort",
    "FleetView",
    "UnifiedOperatorAdminPlane",
]
