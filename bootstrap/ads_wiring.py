from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bootstrap.ads_write_gateway import AdsWriteGateway
from connectors.platform.ads.vault_env import EnvSecretVault
from interfaces.ads.base import AdsReadConnector, AdsWriteConnector
from interfaces.ads.effects_http_client import EffectsHTTPClient
from interfaces.ads.google_ads_connector import GoogleAdsConnector
from interfaces.ads.read_only_proxy import ReadOnlyAdsConnector
from interfaces.ads.read_service import AdsReadService
from interfaces.ads.registry import AdsConnectorRegistry
from interfaces.ads.token_store_adapter import AsyncTokenStoreAdapter
from runtime.actions import ACTION_ADS_APPLY_EXECUTE_V1 as ACTION_ADS_APPLY_EXECUTE_V1
from runtime.ads import (
    AdsCommand,
    AdsGuardrails,
    AdsPlan,
    AdsPort,
    AdsService,
    BreakerConfig,
    BudgetGuardrails,
    CircuitBreaker,
    DailyLimits,
    EventLogSink,
    EventStoreSpendLedger,
)
from runtime.ads.metrics_ingress import AdsMetricsIngress
from runtime.events import EventLog
from runtime.platform.config.env_flags import env_bool, env_csv, env_float
from runtime.platform.outbox.ads_token_store_sqlite import SqliteAdsTokenStore
from runtime.tenancy.paths import TenantPaths

CANON_BOOT_ADS_WIRING_FINAL_OWNER = True
CANON_BOOT_WIRING_ONLY = True


@dataclass(frozen=True)
class AdsRuntime:
    read: AdsReadService
    write_gateway: AdsWriteGateway


def build_ads_runtime(*, tenant_paths: TenantPaths, event_store: Any, event_log: EventLog) -> AdsRuntime:
    """Canonical Ads wiring with a single honest connector surface.

    Only Google Ads is treated as implemented here. Other platforms stay in
    the registry as explicit not_implemented entries instead of looking real
    via connector skeleton modules.
    """

    vault = EnvSecretVault()
    tokens = _ads_tokens(tenant_paths)

    http = EffectsHTTPClient()

    write_registry: AdsConnectorRegistry[AdsWriteConnector] = AdsConnectorRegistry()
    read_registry: AdsConnectorRegistry[AdsReadConnector] = AdsConnectorRegistry()

    google = GoogleAdsConnector(http=http, vault=vault, tokens=tokens)
    write_registry.register(google)
    read_registry.register(ReadOnlyAdsConnector(google))

    sink = EventLogSink(event_store=event_store, default_event_log=event_log)

    limits = DailyLimits(
        max_spend_total=env_float("ADS_MAX_SPEND_TOTAL", 50.0),
        max_spend_per_platform=env_float("ADS_MAX_SPEND_PER_PLATFORM", 50.0),
        max_spend_per_campaign=env_float("ADS_MAX_SPEND_PER_CAMPAIGN", 25.0),
        max_budget_increase_pct=env_float("ADS_MAX_BUDGET_INCREASE_PCT", 10.0),
        allow_creative_changes=env_bool("ADS_ALLOW_CREATIVE_CHANGES", False),
        change_window_utc_start=int(env_float("ADS_CHANGE_WINDOW_UTC_START", 6)),
        change_window_utc_end=int(env_float("ADS_CHANGE_WINDOW_UTC_END", 20)),
    )

    ledger = EventStoreSpendLedger(event_store=event_store)
    guard = BudgetGuardrails(limits=limits, ledger=ledger, sink=sink)

    writes_enabled = env_bool("ENABLE_ADS_WRITE", False)

    breaker = CircuitBreaker(
        cfg=BreakerConfig(
            window_s=int(env_float("ADS_BREAKER_WINDOW_S", 600)),
            max_failures=int(env_float("ADS_BREAKER_MAX_FAILURES", 3)),
            cooloff_s=int(env_float("ADS_BREAKER_COOLOFF_S", 900)),
        )
    )

    write_gateway = AdsWriteGateway(
        registry=write_registry,
        guardrails=guard,
        sink=sink,
        writes_enabled=writes_enabled,
        circuit_breaker=breaker,
    )

    read_service = AdsReadService(registry=read_registry)
    direct = None
    from runtime.ads.connector_wiring import per_connection_readiness_enabled

    if per_connection_readiness_enabled():
        # P4-1: sealed Direct transport (EffectsHTTPClient + the same TokenStore) behind the flag; publication goes
        # through this write_gateway only, the global production_ready stays False.
        from interfaces.ads.yandex_direct_governed_execution import YandexDirectReadConnector
        from runtime.ads.connector_wiring import register_ad_provider_transport

        direct = _direct_transport(tenant_paths, tokens, http, vault, read_service, write_gateway)
        read_registry.register(YandexDirectReadConnector(transport_for=direct.transport_for))
        register_ad_provider_transport(tenant_paths.tenant_id, direct)
    return AdsRuntime(read=read_service, write_gateway=write_gateway)


def _ads_tokens(paths):
    from security.secret_vault import build_default_secret_vault
    return AsyncTokenStoreAdapter(SqliteAdsTokenStore(paths.db_path("ads_oauth_tokens"), vault=build_default_secret_vault))


def _direct_transport(paths, tokens, http, vault, read=None, gateway=None):
    from interfaces.ads.effects_http_client import EffectsFormHTTPClient
    from reliability.idempotency_store import JsonlIdempotencyStore
    from runtime.ads.connector_wiring import DirectAdProviderTransport
    return DirectAdProviderTransport(read_service=read, gateway=gateway, tokens=tokens, http=http,
        oauth_http=EffectsFormHTTPClient(), oauth_vault=vault,
        idempotency_store=JsonlIdempotencyStore(paths.db_path("ads_publication_idempotency").with_suffix(".jsonl")) if gateway is not None else None,
        staging_dir=paths.db_path("ads_creative_staging").with_suffix(""))


def build_direct_control_plane(tenant_id):
    """Same tenant credential/index and OAuth owner, without executor or publication gateway."""
    from pathlib import Path

    from bootstrap.boot_phases import boot_phase_10_resolve_storage_and_paths
    from runtime.ads.connector_wiring import per_connection_readiness_enabled
    if not per_connection_readiness_enabled():
        return None
    _, _, base, _, _ = boot_phase_10_resolve_storage_and_paths(tenant_id=tenant_id)
    paths = TenantPaths(tenant_id=tenant_id, base_root=Path(base).parent)
    return _direct_transport(paths, _ads_tokens(paths), EffectsHTTPClient(), EnvSecretVault())


def build_ads_metrics_ingress(*, ads_runtime: AdsRuntime, event_store: Any) -> AdsMetricsIngress:
    """Read-only connector observations into canonical Event Store, no second ads owner."""
    return AdsMetricsIngress(read_service=ads_runtime.read, event_store=event_store)


class _AdsRuntimePort(AdsPort):
    """Sync adapter for the canonical core AdsService."""

    def __init__(self, runtime: AdsRuntime) -> None:
        self._rt = runtime

    def draft_plan(self, tenant_id: str, spec: dict) -> AdsPlan:
        cmds = []
        for item in (spec or {}).get("commands", []) or []:
            try:
                cmds.append(
                    AdsCommand(
                        platform=str(item.get("platform") or ""),
                        action=str(item.get("action") or ""),
                        payload=dict(item.get("payload") or {}),
                    )
                )
            except Exception:
                continue
        notes = str((spec or {}).get("notes") or "")
        return AdsPlan(commands=cmds, notes=notes)

    def read_metrics(self, tenant_id: str, query: dict) -> dict:
        raise RuntimeError(
            "AdsRuntimePort.read_metrics() requires an async connector. "
            "Wire an async AdsReadConnector instead."
        )


def build_ads_service(ads_runtime: AdsRuntime) -> AdsService:
    g = AdsGuardrails(
        dry_run=env_bool("ADS_DRY_RUN", True),
        plan_only=env_bool("ADS_PLAN_ONLY", True),
        apply_enabled=env_bool("ADS_APPLY_ENABLED", False),
        max_daily_budget=env_float("ADS_MAX_DAILY_BUDGET", 0.0),
        allowed_platforms=env_csv("ADS_ALLOWED_PLATFORMS", ""),
    )
    return AdsService(port=_AdsRuntimePort(ads_runtime), guardrails=g)
