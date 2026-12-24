from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, FastAPI, Header, HTTPException, Request

from config.runtime_environment import load_telegram_settings
from config.validation import validate_telegram_settings
from interfaces.telegram.runner import TelegramRunnerConfig
from interfaces.telegram.webhook_runtime import (
    TelegramWebhookConfig,
    TelegramWebhookRuntime,
)
from runtime.boot.env import env_bool, env_int, resolve_telegram_bot_token
from runtime.decision_gateway import build_runtime_decision_callable
from runtime.handler_loader import import_internal_attr

log = logging.getLogger("runtime.telegram_webhook")

CANON_BOOT_IMPLEMENTATION_OWNER = True


def _load_internal_attr(module_name: str, attr_name: str) -> Any:
    return import_internal_attr(module_name, attr_name)


def _build_runner_config() -> TelegramRunnerConfig:
    numeric = (
        ("poll_timeout_s", "TG_POLL_TIMEOUT_S", 20, 1, 60),
        ("poll_limit", "TG_POLL_LIMIT", 50, 1, 100),
        ("reconcile_every_s", "PAYMENTS_RECONCILE_EVERY_S", 30, 5, 3600),
        ("reconcile_window_min", "PAYMENTS_RECONCILE_WINDOW_MIN", 30, 1, 1440),
        ("ml_train_every_s", "SELF_DRIVING_ML_TRAIN_EVERY_S", 3600, 60, 86400),
        ("ml_monitor_every_s", "SELF_DRIVING_ML_MONITOR_EVERY_S", 60, 10, 3600),
    )
    values = {key: env_int(env, default, lo=low, hi=high)
              for key, env, default, low, high in numeric}
    return TelegramRunnerConfig(
        ml_enabled=env_bool("SELF_DRIVING_ML_ENABLED", True), **values,
    )


def _register_webhook(settings, *, token: str) -> None:
    if not settings.webhook_enabled or not settings.webhook_auto_register:
        return
    router = _load_internal_attr("runtime._internal.effect_router", "EffectRouter")()
    result = router.telegram_set_webhook(
        token=token, url=settings.webhook_url,
        secret_token=settings.webhook_secret,
        drop_pending_updates=settings.webhook_drop_pending_updates,
        max_connections=settings.webhook_max_connections,
        allowed_updates=settings.webhook_allowed_updates,
    )
    if not bool((result or {}).get("ok")):
        raise RuntimeError(f"telegram webhook registration failed: {result}")
    log.info("Telegram webhook registered url=%s path=%s", settings.webhook_url, settings.webhook_path)


def _build_webhook_runtime(*, core: Any, executor: Any, event_store: Any,
                           event_log: Any, payment_outbox: Any,
                           learning_job: Any) -> TelegramWebhookRuntime:
    settings = validate_telegram_settings(load_telegram_settings())
    if not (token := resolve_telegram_bot_token()):
        raise RuntimeError("telegram_token_missing")
    webhook_runtime = TelegramWebhookRuntime(
        decide_fn=build_runtime_decision_callable(issuer=core),
        execute_fn=executor.execute,
        event_store=event_store,
        event_log=event_log,
        payment_outbox=payment_outbox,
        learning_job=learning_job,
        runner_config=_build_runner_config(),
        webhook_config=TelegramWebhookConfig(
            secret_token=settings.webhook_secret, webhook_path=settings.webhook_path,
        ),
    )
    _register_webhook(settings, token=token)
    return webhook_runtime


def _register_external_product_ingress(router, *, core: Any, executor: Any, event_store: Any) -> None:
    """Signed external-product webhooks to the canonical owner."""
    import os

    from adapters.api.fastapi.external_product_webhook_routes import register_external_product_webhook_routes
    from runtime.integration import external_product_ingress as xpi

    tenant_id = os.environ.get("TENANT_ID", "").strip() or "default"
    admins = os.environ.get("ADMIN_USER_IDS", "") or os.environ.get("ADMIN_IDS", "")
    owner = next((value.strip() for value in admins.split(",") if value.strip()), "")

    def ingest(**kwargs):
        return xpi.ingest(core=core, executor=executor, event_store=event_store,
                          tenant_id=tenant_id, owner_user_id=owner, **kwargs)

    register_external_product_webhook_routes(router=router, ingest=ingest)

    from adapters.api.fastapi.public_pages_routes import register_public_pages_routes
    from runtime.integration.public_web_ingress import PublicWebIngress

    register_public_pages_routes(router=router, ingress=PublicWebIngress(
        core=core, executor=executor, event_store=event_store, tenant_id=tenant_id, owner_user_id=owner))


def _register_provider_webhook_ingress(router, *, core: Any, executor: Any) -> None:
    """Opt-in provider ingress shares the existing DecisionCore and Executor."""
    from dataclasses import replace

    from runtime.platform.config.feature_flags import FeatureFlags
    if not FeatureFlags.is_enabled("PROVIDER_WEBHOOK_INBOUND_EXECUTION"):
        return
    from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
    from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
    from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor

    processor = ProviderWebhookInboundProcessor(decision_core=core, executor=executor)
    base_factory = ProviderAdminRouteHandlers.service_factory

    def service_factory(**kwargs):
        service = base_factory(**kwargs)
        admin = getattr(service, "_provider_admin_service", service)
        wired_admin = replace(admin, inbound_processor=processor)
        if admin is service:
            return wired_admin
        class ProviderServiceView:
            def __getattr__(self, name: str) -> Any:
                return wired_admin if name == "_provider_admin_service" else getattr(service, name)
        return ProviderServiceView()

    register_provider_webhook_routes(
        router=router, provider_admin_handlers=ProviderAdminRouteHandlers(service_factory=service_factory),
    )


@dataclass(frozen=True)
class TelegramProcessIngress:
    """What the running bot process lends to the web entrance: its update path, its health and its own loop."""

    process_update: Callable[[dict[str, Any]], Any]
    background: Callable[[], Awaitable[None]]
    health: Callable[[], dict[str, Any]]
    secret_token: str = ""  # empty (long polling): the webhook route refuses everything
    webhook_path: str = "/telegram-webhook/"


def build_telegram_webhook_app(*, core: Any, executor: Any, event_store: Any,
                               event_log: Any, payment_outbox: Any = None,
                               learning_job: Any = None, ingress: TelegramProcessIngress | None = None) -> FastAPI:
    """Web entrance of the bot. The running bot process passes its own ``ingress``; without it the
    app carries the self-contained webhook runtime."""
    runtime = ingress or _build_webhook_runtime(
        core=core, executor=executor, event_store=event_store,
        event_log=event_log, payment_outbox=payment_outbox, learning_job=learning_job,
    )
    router = APIRouter()

    @router.get("/health")
    async def health():
        return {"status": "ok", "transport": "telegram_webhook"} if ingress is None else {"ok": True, **ingress.health()}

    @router.post(runtime.webhook_path)
    async def telegram_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ):
        expected = str(runtime.secret_token or "").strip()
        if not expected or not hmac.compare_digest(expected.encode("utf-8"), (x_telegram_bot_api_secret_token or "").encode("utf-8")):
            raise HTTPException(status_code=401, detail="invalid webhook secret")
        payload = await request.json()
        runtime.process_update(payload)
        return {"ok": True}

    _register_external_product_ingress(router, core=core, executor=executor, event_store=event_store)
    _register_provider_webhook_ingress(router, core=core, executor=executor)
    if env_bool("BAI_TELEGRAM_MINI_APP_ENABLED", False):
        from adapters.api.fastapi.public_pages_routes import register_mini_app_routes
        from runtime.integration.telegram_mini_app import TelegramMiniApp

        register_mini_app_routes(router=router, mini_app=TelegramMiniApp(
            process_update=runtime.process_update, bot_token=resolve_telegram_bot_token()))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        del app
        if ingress is not None:
            background = asyncio.create_task(ingress.background())
            try:
                yield
            finally:
                background.cancel()
            return
        runtime.start()
        try:
            yield
        finally:
            runtime.shutdown()

    app = FastAPI(lifespan=lifespan)
    app.include_router(router)
    return app


# Both public factory names share the exact canonical application builder.
create_telegram_webhook_app = build_telegram_webhook_app


__all__ = [
    "TelegramProcessIngress",
    "build_telegram_webhook_app",
    "create_telegram_webhook_app",
]
