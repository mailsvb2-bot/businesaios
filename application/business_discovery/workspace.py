from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any
from uuid import uuid4

from application.business_constraint import BusinessConstraintRegistry
from application.business_discovery.contracts import DISCOVERY_FIELDS, DiscoveryFieldSpec
from application.business_discovery.ingress import (
    OwnerAssertionIngressResult,
    OwnerBusinessAssertion,
    OwnerBusinessAssertionIngress,
    ProviderBusinessObservationIngress,
    ProviderObservationIngressResult,
)
from application.business_goal import BusinessGoalRegistry
from application.opportunity import OpportunityRegistry
from contracts.event_store import EventStore, supports_event_store
from contracts.opportunity import OpportunityNotFound
from contracts.platforms.market_intelligence_provider_catalog import public_market_profile
from runtime.state import StateSynthesisEngine
from runtime.state.state_contract import StateFieldRecord, StateSynthesizedSnapshot
from shared.types import require_nonempty_text as _required

CANON_BUSINESS_DISCOVERY_WORKSPACE = True
_NON_COVERING_VALUE_KINDS = frozenset({"absent", "stale"})


@dataclass(frozen=True)
class BusinessDiscoveryProgress:
    total_fields: int
    covered_fields: int
    owner_asserted_fields: int
    remaining_fields: int
    complete: bool
    next_field_key: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BusinessDiscoveryWorkspace:
    """Authenticated workspace projection over canonical discovery owners.

    This class does not own persistence. Writes delegate to
    OwnerBusinessAssertionIngress; reads come from the canonical state snapshot
    store already owned by runtime.state.
    """

    def __init__(
        self,
        *,
        ingress: OwnerBusinessAssertionIngress,
        state_engine: StateSynthesisEngine,
        goal_registry: BusinessGoalRegistry | None = None,
        constraint_registry: BusinessConstraintRegistry | None = None,
        provider_observation_ingress: ProviderBusinessObservationIngress | None = None,
        legacy_onboarding_reader: LegacyOnboardingEventReader | None = None,
        legacy_onboarding_migrator: LegacyOnboardingMigrator | None = None,
        public_market_loop_factory=None,
        public_market_idempotency_store=None,
        public_market_evidence_store=None,
        opportunity_registry: OpportunityRegistry | None = None,
    ) -> None:
        if state_engine.snapshot_store is None:
            raise ValueError("canonical durable StateSnapshotStore is required")
        self._ingress = ingress
        self._state = state_engine
        self._goals = goal_registry
        self._constraints = constraint_registry
        self._provider_observations = provider_observation_ingress
        if (legacy_onboarding_reader is None) != (legacy_onboarding_migrator is None):
            raise ValueError("legacy onboarding reader and migrator must be configured together")
        self._legacy_onboarding_reader = legacy_onboarding_reader
        self._legacy_onboarding_migrator = legacy_onboarding_migrator
        self._public_market_loop_factory = public_market_loop_factory
        self._public_market_idempotency_store = public_market_idempotency_store
        self._public_market_evidence_store = public_market_evidence_store
        self._opportunities = opportunity_registry
        self._public_market_read_lock = RLock()

    def read_public_market(self, *, tenant_id: str, business_id: str, query: str, idempotency_key: str, provider: str = "github_open_products") -> dict[str, Any]:
        if self._public_market_loop_factory is None or self._public_market_idempotency_store is None:
            raise RuntimeError("public_market_provider_not_configured")
        with self._public_market_read_lock:
            return _observe_public_market(loop=self._public_market_loop_factory(),
                idempotency_store=self._public_market_idempotency_store, tenant_id=tenant_id,
                business_id=business_id, query=query, idempotency_key=idempotency_key, provider=provider)

    def list_public_market_candidates(self, *, tenant_id: str, business_id: str) -> list[dict[str, Any]]:
        if self._opportunities is None:
            raise RuntimeError("opportunity_registry_unavailable")
        return self._opportunities.public_market_candidates(tenant_id=tenant_id, business_id=business_id)

    def qualify_public_market(self, *, tenant_id: str, business_id: str, actor_id: str,
                              source_url: str, research_focus: str, query: str = "", observation_key: str = "", observation_id: str = "", provider: str = "github_open_products", evidence_id: str | None = None) -> dict[str, Any]:
        from reliability.idempotency_contract import IdempotencyState
        from reliability.idempotency_scope import hash_scope_seed

        if self._opportunities is None or self._public_market_idempotency_store is None:
            raise RuntimeError("opportunity_registry_unavailable")
        if research_focus not in {"customer_need", "integration_feasibility", "competitive_features"}:
            raise ValueError("market_research_focus_invalid")
        with self._public_market_read_lock:
            if evidence_id is not None:
                observed = self._historical_market_source(tenant_id, business_id, evidence_id)
                query, provider, observation_id = (observed[k] for k in ("query", "provider", "observation_id"))
            else:
                key, query = _public_market_key(tenant_id, business_id, query, observation_key, provider)
                record = self._public_market_idempotency_store.get(key=key)
                if (record is None or record.state is not IdempotencyState.COMPLETED
                        or not record.idempotency_key.same_scope(key)):
                    raise LookupError("verified_observation_not_found")
                observed = _verified_market_record(record.metadata.get("response_payload"), record.result_ref,
                                                   tenant_id, business_id, query, provider)
                if observed["observation_id"] != observation_id:
                    raise LookupError("verified_observation_not_found")
            rows = [row for row in observed["records"] if isinstance(row, Mapping) and row.get("url") == source_url]
            url_pattern = r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+" if provider == "github_open_products" else r"https://ted\.europa\.eu/en/notice/[0-9]{1,8}-[0-9]{4}/html"
            if len(rows) != 1 or not re.fullmatch(url_pattern, source_url):
                raise LookupError("verified_market_source_not_found")
            identity = "market-research:" + hash_scope_seed(tenant_id, business_id, observation_id, source_url, research_focus)
            source = {"ingress": "public_market_owner_qualification", "owner_confirmed": True,
                      "observation_id": observation_id, "query": query, "url": source_url, "research_focus": research_focus,
                      "title": rows[0]["title"], "observed_at": observed["summary"]["observed_at"]}
            if provider == "ted_public_procurement":
                source.update(provider=provider, publication_date=rows[0]["publication_date"], notice_type=rows[0]["notice_type"])
            if observed.get("evidence_id"):
                source["evidence_id"] = observed["evidence_id"]
            scope = dict(tenant_id=tenant_id, business_id=business_id, opportunity_id=identity)
            # Selecting one verified source must not project every historical
            # opportunity in a growing business. The existing opportunity
            # owner checks and projects only the requested entity.
            try:
                existing = self._opportunities.public_market_candidate(**scope)
            except OpportunityNotFound:
                existing = None
            if existing is None:
                self._opportunities.create(**scope, idempotency_key=identity,
                    source_kind=public_market_profile(provider)["evidence_kind"], stage_key="research_candidate",
                    event_metadata={"actor_id": _required(actor_id, "actor_id"), "provenance": source})
                existing = self._opportunities.public_market_candidate(**scope)
            if existing["source"] != source:
                raise PublicMarketReadConflict("market_candidate_provenance_conflict")
            return existing

    def _historical_market_source(self, tenant, business, evidence_id):
        # The retained canonical provider observation is sufficient for research only.
        if self._public_market_evidence_store is None:
            raise RuntimeError("market_observation_evidence_unavailable")
        record = self._public_market_evidence_store.get(tenant_id=tenant, evidence_id=evidence_id)
        try:
            from application.evidence.market_intelligence_evidence import current_public_market_observation
            payload, rows = current_public_market_observation(record, tenant, business, datetime.now(UTC))
            if record.evidence_id != evidence_id:
                raise ValueError("evidence_id_mismatch")
            provider, summary = record.source, payload["summary"]
            return {"provider": provider, "evidence_id": evidence_id, "query": payload["query"],
                    "observation_id": payload["observation_id"], "summary": summary,
                    "records": [{**row["evidence"], "url": row["url"], "title": row["title"]}
                                for row in rows if row["evidence"]["not_customer_count"] is True]}
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise LookupError("verified_observation_not_found") from exc

    def review_public_market_candidate(self, *, tenant_id, business_id, actor_id, **review):
        if self._opportunities is None:
            raise RuntimeError("opportunity_registry_unavailable")
        with self._public_market_read_lock:
            return self._opportunities.review_public_market_candidate(tenant_id=tenant_id, business_id=business_id,
                actor_id=_required(actor_id, "actor_id"), **review)

    def describe(
        self,
        *,
        tenant_id: str,
        business_id: str,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        tenant = _required(tenant_id, "tenant_id")
        business = _required(business_id, "business_id")
        actor = str(actor_id or "").strip()
        if actor:
            self._migrate_legacy_onboarding(
                tenant_id=tenant,
                business_id=business,
                actor_id=actor,
            )
        snapshot = self._state.snapshot_store.load_latest(
            tenant_id=tenant,
            business_id=business,
        )
        fields = tuple(
            self._field_view(spec=spec, snapshot=snapshot)
            for spec in DISCOVERY_FIELDS.values()
        )
        progress = _progress(fields)
        return {
            "tenant_id": tenant,
            "business_id": business,
            "state_id": None if snapshot is None else snapshot.state_id,
            "schema_version": "business_discovery_workspace@v1",
            "fields": list(fields),
            "progress": progress.to_dict(),
        }

    def assert_owner(
        self,
        *,
        assertion: OwnerBusinessAssertion,
        idempotency_key: str,
        recorded_at_ms: int | None = None,
    ) -> dict[str, Any]:
        result = self._ingress.ingest(
            assertion=assertion,
            idempotency_key=idempotency_key,
            recorded_at_ms=recorded_at_ms,
        )
        view = self.describe(
            tenant_id=assertion.tenant_id,
            business_id=assertion.business_id,
            actor_id=assertion.actor_id,
        )
        view["assertion"] = _result_payload(result)
        return view

    def reconcile_provider_evidence(
        self,
        *,
        tenant_id: str,
        business_id: str,
        evidence_id: str,
    ) -> dict[str, Any]:
        if self._provider_observations is None:
            raise RuntimeError("canonical provider observation ingress is not configured")
        result = self._provider_observations.reconcile(
            tenant_id=_required(tenant_id, "tenant_id"),
            business_id=_required(business_id, "business_id"),
            evidence_id=_required(evidence_id, "evidence_id"),
        )
        view = self.describe(tenant_id=tenant_id, business_id=business_id)
        view["provider_reconciliation"] = _provider_result_payload(result)
        return view

    def list_goals(self, *, tenant_id: str, business_id: str) -> list[dict[str, Any]]:
        if self._goals is None:
            raise RuntimeError("canonical BusinessGoalRegistry is not configured")
        return _list_registry(self._goals, tenant_id, business_id)

    def create_goal(
        self,
        *,
        tenant_id: str,
        business_id: str,
        actor_id: str,
        idempotency_key: str,
        confirmed: bool,
        goal_id: str,
        goal_kind: str,
        target_key: str | None = None,
        metric: str | None = None,
        baseline: float | None = None,
        target: float | None = None,
        deadline_at_ms: int | None = None,
        constraint_ids: tuple[str, ...] = (),
        parent_goal_id: str | None = None,
        priority: int = 50,
        occurred_at_ms: int | None = None,
    ) -> dict[str, Any]:
        if confirmed is not True:
            raise ValueError("explicit owner confirmation is required for canonical goal creation")
        if self._goals is None:
            raise RuntimeError("canonical BusinessGoalRegistry is not configured")
        scope, actor = _owner_creation_scope(tenant_id, business_id, actor_id, idempotency_key)
        goal = self._goals.create(
            **scope,
            goal_id=_required(goal_id, "goal_id"),
            goal_kind=_required(goal_kind, "goal_kind"),
            target_key=target_key,
            metric=metric,
            baseline=baseline,
            target=target,
            deadline_at_ms=deadline_at_ms,
            owner_id=actor,
            constraint_ids=constraint_ids,
            parent_goal_id=parent_goal_id,
            priority=priority,
            occurred_at_ms=occurred_at_ms,
        )
        return _jsonable_dataclass(goal)

    def list_constraints(
        self,
        *,
        tenant_id: str,
        business_id: str,
    ) -> list[dict[str, Any]]:
        if self._constraints is None:
            raise RuntimeError("canonical BusinessConstraintRegistry is not configured")
        return _list_registry(self._constraints, tenant_id, business_id)

    def create_constraint(
        self,
        *,
        tenant_id: str,
        business_id: str,
        actor_id: str,
        idempotency_key: str,
        confirmed: bool,
        constraint_id: str,
        constraint_kind: str,
        severity: str = "hard",
        subject_type: str | None = None,
        subject_id: str | None = None,
        state_key: str | None = None,
        comparison: str | None = None,
        threshold: float | None = None,
        occurred_at_ms: int | None = None,
    ) -> dict[str, Any]:
        if confirmed is not True:
            raise ValueError(
                "explicit owner confirmation is required for canonical constraint creation"
            )
        if self._constraints is None:
            raise RuntimeError("canonical BusinessConstraintRegistry is not configured")
        scope, _ = _owner_creation_scope(tenant_id, business_id, actor_id, idempotency_key)
        constraint = self._constraints.create(
            **scope,
            constraint_id=_required(constraint_id, "constraint_id"),
            constraint_kind=_required(constraint_kind, "constraint_kind"),
            severity=severity,
            subject_type=subject_type,
            subject_id=subject_id,
            state_key=state_key,
            comparison=comparison,
            threshold=threshold,
            occurred_at_ms=occurred_at_ms,
        )
        return _jsonable_dataclass(constraint)

    def _migrate_legacy_onboarding(
        self,
        *,
        tenant_id: str,
        business_id: str,
        actor_id: str,
    ) -> None:
        if self._legacy_onboarding_reader is None or self._legacy_onboarding_migrator is None:
            return
        snapshot = self._legacy_onboarding_reader.read(
            tenant_id=tenant_id,
            user_id=actor_id,
        )
        if snapshot is None:
            return
        self._legacy_onboarding_migrator.migrate(
            settings=snapshot.settings,
            tenant_id=tenant_id,
            business_id=business_id,
            actor_id=actor_id,
            observed_at_ms=snapshot.observed_at_ms,
        )

    @staticmethod
    def _field_view(
        *,
        spec: DiscoveryFieldSpec,
        snapshot: StateSynthesizedSnapshot | None,
    ) -> dict[str, Any]:
        record = None if snapshot is None else snapshot.fields.get(spec.field_path)
        owner_asserted = _field_role(record, spec, "epistemic_status", "OWNER_ASSERTED")
        covered = _is_covered(record)
        status = _status(record)
        return {
            "key": spec.key,
            "domain": spec.domain,
            "field_path": spec.field_path,
            "value_kind": spec.value_kind.value,
            "allowed_values": list(spec.allowed_values),
            "legacy_sources": list(spec.legacy_sources),
            "status": status,
            "covered": covered,
            "owner_asserted": owner_asserted,
            "provider_observed": _field_role(record, spec, "observation_role", "PROVIDER_OBSERVED"),
            "epistemic_status": None if record is None else record.meta.get("epistemic_status"),
            "provider_key": None if record is None else record.meta.get("provider_key"),
            "value": None if record is None else record.value,
            "source": None if record is None else record.source,
            "observed_at_ms": None if record is None else record.observed_at_ms,
            "freshness_status": None if record is None else record.freshness_status,
            "conflict": False if record is None else bool(record.conflict),
            "evidence_ids": (
                []
                if record is None
                else [str(item.evidence_id) for item in record.evidence_refs]
            ),
        }


def _owner_creation_scope(tenant_id, business_id, actor_id, idempotency_key):
    actor = _required(actor_id, "actor_id")
    return dict(tenant_id=_required(tenant_id, "tenant_id"), business_id=_required(business_id, "business_id"),
                idempotency_key=_required(idempotency_key, "idempotency_key"),
                event_metadata={"actor_id": actor, "provenance": {"ingress": "business_discovery", "owner_confirmed": True}}), actor


def _list_registry(registry, tenant_id, business_id):
    return [_jsonable_dataclass(item) for item in registry.list_for_business(
        tenant_id=_required(tenant_id, "tenant_id"), business_id=_required(business_id, "business_id"))]


def _jsonable_dataclass(value: object) -> dict[str, Any]:
    return {key: item.value if hasattr(item, "value") and isinstance(item.value, str) else item
            for key, item in asdict(value).items()}


def _field_role(record: StateFieldRecord | None, spec: DiscoveryFieldSpec, key: str, role: str) -> bool:
    return record is not None and str(record.meta.get("business_discovery_field_key") or "") == spec.key and str(record.meta.get(key) or "") == role


def _is_covered(record: StateFieldRecord | None) -> bool:
    return record is not None and str(record.value_kind) not in _NON_COVERING_VALUE_KINDS


def _status(record: StateFieldRecord | None) -> str:
    if record is None:
        return "missing"
    if bool(record.conflict):
        return "conflict"
    value_kind = str(record.value_kind or "")
    if value_kind == "unknown":
        return "unknown"
    if value_kind in _NON_COVERING_VALUE_KINDS:
        return value_kind
    return "known"


def _progress(fields: tuple[dict[str, Any], ...]) -> BusinessDiscoveryProgress:
    total = len(fields)
    covered = sum(1 for item in fields if bool(item["covered"]))
    owner_asserted = sum(1 for item in fields if bool(item["owner_asserted"]))
    next_key = next(
        (str(item["key"]) for item in fields if not bool(item["covered"])),
        None,
    )
    return BusinessDiscoveryProgress(
        total_fields=total,
        covered_fields=covered,
        owner_asserted_fields=owner_asserted,
        remaining_fields=max(0, total - covered),
        complete=covered == total,
        next_field_key=next_key,
    )


def _provider_result_payload(result: ProviderObservationIngressResult) -> dict[str, Any]:
    return {
        "evidence_id": result.evidence_id,
        "state_id": result.state_id,
        "observed_fields": list(result.observed_fields),
        "verified_fields": list(result.verified_fields),
        "conflicted_fields": list(result.conflicted_fields),
        "replayed": result.replayed,
    }


def _result_payload(result: OwnerAssertionIngressResult) -> dict[str, Any]:
    return {
        "fact_id": result.fact_id,
        "evidence_id": result.evidence_id,
        "state_id": result.state_id,
        "field_path": result.field_path,
        "replayed": result.replayed,
    }


CANON_BUSINESS_DISCOVERY_LEGACY_ONBOARDING_MIGRATION = True
_LEGACY_SETTINGS_KEY = "autopilot:session"
_MIGRATION_NAMESPACE = "business-discovery-legacy-onboarding@v1"

_OLD_STAGE_ORDER = {
    "diag:what": 0,
    "diag:avg_check": 1,
    "diag:margin": 2,
    "diag:region": 3,
    "diag:has_clients": 4,
    "budget:7d": 5,
    "pick:offer": 6,
    "pick:channel": 7,
    "ads:connect": 8,
    "ready:launch": 9,
    "running": 10,
    "audit:stop_loss": 11,
}


@dataclass(frozen=True)
class LegacyOnboardingField:
    field_key: str
    value: Any


@dataclass(frozen=True)
class LegacyOnboardingMigrationResult:
    migrated: tuple[str, ...]
    assertions: tuple[OwnerAssertionIngressResult, ...]


@dataclass(frozen=True)
class LegacyOnboardingSnapshot:
    settings: Mapping[str, Any]
    observed_at_ms: int


class LegacyOnboardingEventReader:
    """Read the latest durable legacy onboarding setting for one owner.

    The reader is intentionally narrow: it reads only the canonical
    user_setting_set event for autopilot:session within the exact tenant/user
    scope and preserves the source event timestamp so migration replays remain
    deterministic.
    """

    def __init__(self, *, event_store: EventStore) -> None:
        if not supports_event_store(event_store):
            raise ValueError("canonical EventStore is required")
        self._events = event_store

    def read(
        self,
        *,
        tenant_id: str,
        user_id: str,
    ) -> LegacyOnboardingSnapshot | None:
        tenant = str(tenant_id or "").strip()
        user = str(user_id or "").strip()
        if not tenant:
            raise ValueError("tenant_id is required")
        if not user:
            raise ValueError("user_id is required")

        latest: tuple[int, int, object] | None = None
        ordinal = 0
        for raw_event in self._events.iter_events(
            tenant_id=tenant,
            start_ms=0,
            user_id=user,
            event_type="user_setting_set",
        ):
            ordinal += 1
            event = dict(raw_event)
            payload = event.get("payload")
            if not isinstance(payload, Mapping):
                continue
            if str(payload.get("key") or "").strip() != _LEGACY_SETTINGS_KEY:
                continue
            timestamp = event.get("timestamp_ms")
            if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
                raise ValueError("legacy onboarding event timestamp must be a positive integer")
            value = payload.get("value")
            candidate = (int(timestamp), ordinal, value)
            if latest is None or candidate[:2] >= latest[:2]:
                latest = candidate

        if latest is None:
            return None
        observed_at_ms, _, session = latest
        if not isinstance(session, Mapping):
            return None
        return LegacyOnboardingSnapshot(
            settings={_LEGACY_SETTINGS_KEY: dict(session)},
            observed_at_ms=observed_at_ms,
        )


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _stage_at_least(stage: str, minimum: str) -> bool:
    current = _OLD_STAGE_ORDER.get(str(stage or "").strip())
    required = _OLD_STAGE_ORDER.get(minimum)
    return current is not None and required is not None and current >= required


def legacy_onboarding_fields(settings: Mapping[str, Any] | None) -> tuple[LegacyOnboardingField, ...]:
    """Project durable legacy onboarding settings into canonical discovery values.

    This is deliberately a one-way compatibility reader. It owns no storage and
    does not make legacy session state authoritative. Ambiguous default values
    from the old Diagnostics dataclass are ignored unless the persisted stage
    proves that the corresponding question was completed.
    """

    root = _mapping(settings)
    session = _mapping(root.get(_LEGACY_SETTINGS_KEY))
    if not session:
        return ()
    diag = _mapping(session.get("diag"))
    stage = str(session.get("stage") or "").strip()
    out: list[LegacyOnboardingField] = []

    what = diag.get("what")
    if isinstance(what, str) and what.strip():
        out.append(LegacyOnboardingField("offer.summary", what.strip()))

    region = diag.get("region")
    if isinstance(region, str) and region.strip():
        out.append(LegacyOnboardingField("market.region", region.strip()))

    if "avg_check_rub" in diag:
        amount_rub = diag.get("avg_check_rub")
        if isinstance(amount_rub, bool) or not isinstance(amount_rub, int) or amount_rub < 0:
            raise ValueError("legacy avg_check_rub must be a non-negative integer")
        out.append(
            LegacyOnboardingField(
                "economics.average_check",
                {"amount_minor": amount_rub * 100, "currency": "RUB"},
            )
        )
    elif "avg_check_minor" in diag and _stage_at_least(stage, "diag:margin"):
        amount_minor = diag.get("avg_check_minor")
        currency = diag.get("currency")
        if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or amount_minor < 0:
            raise ValueError("legacy avg_check_minor must be a non-negative integer")
        if not isinstance(currency, str) or not currency.strip():
            raise ValueError("legacy average check currency is required")
        out.append(
            LegacyOnboardingField(
                "economics.average_check",
                {"amount_minor": amount_minor, "currency": currency.strip().upper()},
            )
        )

    if "margin_pct" in diag and (
        "avg_check_rub" in diag or _stage_at_least(stage, "diag:region")
    ):
        margin = diag.get("margin_pct")
        if isinstance(margin, bool) or not isinstance(margin, int | float):
            raise ValueError("legacy margin_pct must be numeric")
        out.append(LegacyOnboardingField("economics.margin_pct", margin))

    has_clients = diag.get("has_clients")
    if has_clients not in (None, "", "unknown"):
        if not isinstance(has_clients, str):
            raise ValueError("legacy has_clients must be text")
        normalized_clients = has_clients.strip().lower()
        if normalized_clients not in {"yes", "no", "some"}:
            raise ValueError("legacy has_clients value is unsupported")
        out.append(LegacyOnboardingField("sales.has_clients", normalized_clients))

    if "budget_minor_7d" in diag and _stage_at_least(stage, "pick:offer"):
        budget = diag.get("budget_minor_7d")
        currency = diag.get("budget_currency")
        if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0:
            raise ValueError("legacy budget_minor_7d must be a non-negative integer")
        if not isinstance(currency, str) or not currency.strip():
            raise ValueError("legacy budget currency is required")
        out.append(
            LegacyOnboardingField(
                "acquisition.test_budget_7d",
                {"amount_minor": budget, "currency": currency.strip().upper()},
            )
        )

    seen: set[str] = set()
    for item in out:
        if item.field_key in seen:
            raise ValueError(f"duplicate legacy migration target: {item.field_key}")
        seen.add(item.field_key)
    return tuple(out)


class LegacyOnboardingMigrator:
    """One-way legacy settings -> canonical owner assertion ingress."""

    def __init__(self, *, ingress: OwnerBusinessAssertionIngress) -> None:
        self._ingress = ingress

    def migrate(
        self,
        *,
        settings: Mapping[str, Any] | None,
        tenant_id: str,
        business_id: str,
        actor_id: str,
        observed_at_ms: int,
        recorded_at_ms: int | None = None,
    ) -> LegacyOnboardingMigrationResult:
        migrated: list[str] = []
        assertions: list[OwnerAssertionIngressResult] = []
        for item in legacy_onboarding_fields(settings):
            result = self._ingress.ingest(
                assertion=OwnerBusinessAssertion(
                    tenant_id=tenant_id,
                    business_id=business_id,
                    actor_id=actor_id,
                    field_key=item.field_key,
                    value=item.value,
                    observed_at_ms=int(observed_at_ms),
                    occurred_at_ms=int(observed_at_ms),
                    correlation_id=_MIGRATION_NAMESPACE,
                ),
                idempotency_key=(
                    f"{_MIGRATION_NAMESPACE}:{int(observed_at_ms)}:{item.field_key}"
                ),
                recorded_at_ms=recorded_at_ms,
            )
            migrated.append(item.field_key)
            assertions.append(result)
        return LegacyOnboardingMigrationResult(
            migrated=tuple(migrated),
            assertions=tuple(assertions),
        )


# Owner-authorized observation input: reuse the existing market loop and
# idempotency owner. No commercial decision or dispatch originates here.
class PublicMarketReadConflict(RuntimeError):
    pass


def _public_market_key(tenant: str, business: str, query: str, idempotency_key: str, provider: str = "github_open_products"):
    from reliability.idempotency_scope import build_idempotency_key

    if not tenant or not business:
        raise ValueError("verified_business_scope_required")
    query = " ".join(query.split())
    if provider not in {"github_open_products", "ted_public_procurement"}:
        raise ValueError("public_market_source_not_allowed")
    if not (re.fullmatch(r"CPV [0-9]{8}", query) if provider == "ted_public_procurement" else
            re.fullmatch(r"[\w -]{3,120}", query, re.UNICODE) and not re.search(r"\d{7,}", query)):
        raise ValueError("public_market_query_invalid")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", idempotency_key):
        raise ValueError("public_market_idempotency_key_required")
    return build_idempotency_key(tenant_id=tenant, namespace="business_discovery.public_market",
        operation="observe", key=idempotency_key, semantic_scope={"business_id": business, "query": query, **({"provider": provider} if provider != "github_open_products" else {})}), query


def _verified_market_record(recorded, result_ref, tenant, business, query, provider="github_open_products"):
    if (not isinstance(recorded, Mapping) or recorded.get("business_id") != business
            or recorded.get("tenant_id") != tenant or recorded.get("query") != query
            or recorded.get("status") != "verified_observation" or not result_ref
            or recorded.get("observation_id") != result_ref
            or recorded.get("provider") != provider
            or recorded.get("commercial_action_executed") is not False or recorded.get("ad_spend") is not False
            or not isinstance(recorded.get("summary"), Mapping)
            or recorded["summary"].get("evidence_kind") != public_market_profile(provider)["evidence_kind"]
            or not recorded["summary"].get("observed_at") or not isinstance(recorded.get("records"), list)):
        raise PublicMarketReadConflict("public_market_replay_not_available")
    return recorded


def _observe_public_market(*, loop, idempotency_store, tenant_id: str, business_id: str, query: str, idempotency_key: str, provider: str = "github_open_products") -> dict[str, Any]:
    from reliability.idempotency_contract import IdempotencyResolution

    tenant, business = tenant_id.strip(), business_id.strip()
    key, query = _public_market_key(tenant, business, query, idempotency_key, provider)
    owner = "market-observation:" + uuid4().hex
    reservation = idempotency_store.reserve(key=key, owner_id=owner, lease_ttl_seconds=300)
    if reservation.resolution is IdempotencyResolution.REPLAY_COMPLETED:
        recorded = _verified_market_record(reservation.record.metadata.get("response_payload"),
                                           reservation.replay_result_ref, tenant, business, query, provider)
        return {**recorded, "summary": {**recorded["summary"], "observation_replayed": True}}
    if reservation.resolution is not IdempotencyResolution.ACCEPTED:
        raise PublicMarketReadConflict(reservation.resolution.value)
    try:
        observation = _read_public_market(loop=loop, tenant=tenant, business=business, query=query,
                            idempotency_key=idempotency_key, provider=provider)
    except Exception:
        idempotency_store.mark_failed(key=key, owner_id=owner, reason="public_market_observation_failed")
        raise
    idempotency_store.mark_completed(key=key, owner_id=owner,
        result_ref=observation["observation_id"], metadata_patch={"response_payload": observation})
    return observation


def _read_public_market(*, loop, tenant: str, business: str, query: str, idempotency_key: str, provider: str = "github_open_products") -> dict[str, Any]:
    from execution.market_intelligence_models import MarketIntelligenceIngestionRequest
    from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope

    request = MarketIntelligenceIngestionRequest(
        tenant_id=tenant, provider=provider, source_family="content_platform",
        action_type="sync_content_publications", query=query, limit=10,
        metadata={"schedule_occurrence": idempotency_key},
    )
    scope = MarketIntelligenceTenancyScope(tenant_id=tenant, business_id=business,
        allowed_providers=(provider,), max_limit=10)
    result = loop.run(request, tenancy_scope=scope)
    summary = dict(result.get("world_state_patch", {}).get("summary") or {})
    if (result.get("ok") is False or result.get("executed") is False
            or result.get("business_id") != business or result.get("tenant_id") != tenant or result.get("provider") != provider
            or not result.get("governance", {}).get("provider_validated")
            or summary.get("evidence_kind") != public_market_profile(provider)["evidence_kind"] or not summary.get("observed_at")):
        raise RuntimeError("public_market_observation_unverified")
    summary["observation_replayed"] = bool(summary.get("observation_replayed") or result.get("idempotency_hit"))
    rows = []
    for row in result.get("records", []):
        if not isinstance(row, Mapping):
            continue
        evidence = row.get("evidence") or {}
        rows.append({"title": row.get("title"), "url": row.get("url"),
                     "description": row.get("body"), "stars": evidence.get("stars"),
                     "forks": evidence.get("forks"), "updated_at": evidence.get("updated_at"),
                     **({key: evidence.get(key) for key in ("publication_date", "notice_type")} if provider == "ted_public_procurement" else {})})
    return {"tenant_id": tenant, "business_id": business, "query": query,
            "provider": provider, "status": "verified_observation",
            "summary": summary, "records": rows, "observation_id": str(result["idempotency_key"]),
            "commercial_action_executed": False, "ad_spend": False,
            "evidence_id": (result.get("derived_evidence") or {}).get("evidence_id")}


__all__ = [
    "CANON_BUSINESS_DISCOVERY_LEGACY_ONBOARDING_MIGRATION",
    "CANON_BUSINESS_DISCOVERY_WORKSPACE",
    "BusinessDiscoveryProgress",
    "BusinessDiscoveryWorkspace",
    "PublicMarketReadConflict",
    "LegacyOnboardingEventReader",
    "LegacyOnboardingField",
    "LegacyOnboardingMigrationResult",
    "LegacyOnboardingMigrator",
    "LegacyOnboardingSnapshot",
    "legacy_onboarding_fields",
]
