"""Public web pages without an account: business page with a lead form, promotion entry and event links.

Reads are projections. The only write, a website lead, goes WorldState -> DecisionCore -> executor -> sales_pipeline@v1
``web_lead`` and is confirmed by reading the recorded fact back.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import replace
from html import escape
from typing import Any
from urllib.parse import quote

from application.business_flows import promotions as pm
from application.business_flows import public_business_entry as entry
from application.business_flows import public_events as pe
from application.business_flows.projection import flow_payloads
from application.organization.registry import active_businesses
from runtime.decision_gateway import DecisionGatewayContractError, execute_runtime_decision
from runtime.messaging_ingress import MessagingIngressEvent, messaging_event_to_world_state
from runtime.platform.config.env_flags import env_str

LOGGER = logging.getLogger(__name__)
SOURCE = "public_business_form"
Page = tuple[int, str, str]  # (status, html, redirect location)


def _message(status: int, text: str, note: str = "") -> Page:
    return status, entry.page(text, f"<h1>{escape(text)}</h1>" + (f"<p>{escape(note)}</p>" if note else "")), ""


class PublicWebIngress:
    def __init__(self, *, core: Any, executor: Any, event_store: Any, tenant_id: str, owner_user_id: str) -> None:
        self._core, self._executor, self._store = core, executor, event_store
        self._tenant, self._owner = tenant_id, owner_user_id

    def _facts(self, kind: str, business_id: str | None = None) -> list[dict[str, Any]]:
        return flow_payloads(self._store, tenant_id=self._tenant, event_type=kind, business_id=business_id)

    def business(self, token: str, query: Mapping[str, str], form: Mapping[str, object] | None = None) -> Page:
        """GET shows the form; POST records one lead."""
        active = active_businesses(self._store, tenant_id=self._tenant)
        try:
            business_id = entry.resolve_entry(token, active)
        except LookupError:
            return _message(404, "Страница бизнеса недоступна")
        given = query if form is None else form
        view = {"source": str(given.get("source") or ""), "campaign_ref": str(given.get("campaign_ref") or "")}
        name = active[business_id]
        if form is None:
            return 200, entry.form_page(name, **view), ""
        accepted = _message(200, "Спасибо", "Заявка передана бизнесу. С Вами свяжутся по указанному контакту.")
        if str(form.get("company") or "").strip():
            return accepted  # honeypot: automated submission is dropped without telling the sender
        try:
            clean = entry.clean_form(form)
        except ValueError as exc:
            return 400, entry.form_page(name, **view, error=str(exc)), ""
        if not self._owner:
            return _message(503, "Заявки временно не принимаются")
        key = entry.submission_key(business_id, clean)

        def recorded() -> bool:
            return any(p.get("dedupe_key") == key for p in self._facts("sales_pipeline@v1", business_id))

        if recorded():
            return accepted
        now = int(time.time() * 1000)
        base = messaging_event_to_world_state(MessagingIngressEvent(channel="telegram", user_id=self._owner, chat_id=self._owner,
                                                                    tenant_id=self._tenant, timestamp_ms=now))
        state = replace(base, session={**dict(base.session), "source": SOURCE, "web_business_id": business_id, "web_form": clean})
        try:
            execute_runtime_decision(issuer=self._core, executor=self._executor, state=state)
        except DecisionGatewayContractError:  # refused or failed: the visitor is told below, the reason stays in the log
            LOGGER.warning("website lead was not accepted", exc_info=True, extra={"business_id": business_id})
        if recorded():
            return accepted
        return 409, entry.form_page(name, **view, error="Заявка не принята. Укажите один контакт или попробуйте позже."), ""

    def personal_data(self, token: str, *, confirmed: bool) -> Page | bytes:
        """GET explains, POST burns the one-time link and returns the archive (link previews never spend it)."""
        import io
        import json
        import zipfile

        from core.privacy.data_rights import DataExportRequest, DataRightsService
        from runtime.handler_impl.domains.user_ops import privacy_export_link
        from runtime.platform.privacy.event_store_data_source import (
            ClientFactsDataSource,
            EventStoreUserDataSource,
            sha256_hex,
        )

        key, now = sha256_hex(token), int(time.time() * 1000)
        person = privacy_export_link(self._facts("privacy_export@v1"), key, now_ms=now)
        if not person:
            return _message(410, "Ссылка больше не действует", "Запросите новую в боте: /export_data")
        if not confirmed:
            return 200, entry.page("Ваши данные", "<h1>Ваши данные</h1><p>Архив скачивается один раз. Храните его там, где к нему нет доступа у других.</p>"
                                                  "<form method=post><button>Скачать архив</button></form>"), ""
        base = messaging_event_to_world_state(MessagingIngressEvent(channel="telegram", user_id=person, chat_id=person, tenant_id=self._tenant, timestamp_ms=now))
        state = replace(base, session={**dict(base.session), "source": "privacy_export_page", "export_key": key})
        try:
            execute_runtime_decision(issuer=self._core, executor=self._executor, state=state)
        except DecisionGatewayContractError:
            LOGGER.warning("personal data export was not accepted", exc_info=True)
        if privacy_export_link(self._facts("privacy_export@v1"), key, now_ms=now):  # still unspent: the decision was not carried out
            return _message(503, "Не удалось подготовить архив", "Попробуйте ещё раз через минуту.")
        data = DataRightsService(sources={"events": EventStoreUserDataSource(self._store), "business_records": ClientFactsDataSource(self._store)}).export_user(
            DataExportRequest(tenant_id=self._tenant, user_id=person))
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("my-data.json", json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True, default=str))
        return packed.getvalue()

    def promotion(self, source: str) -> Page:
        """Neutral promotion destination: only the messengers this business has really connected."""
        from runtime.handler_impl.domains.business_catalog_ops import _destination

        token = pm.parse_start_payload(source) or source
        try:
            campaign = pm.by_token(pm.replay(self._facts("bookings@v1")), token)
            destination = _destination(campaign, tenant_id=self._tenant, event_store=self._store)
        except ValueError:
            return _message(410, "Эта ссылка больше не активна", "Откройте актуальное предложение заново.")
        labels = {"telegram": "Telegram", "vk": "ВКонтакте", "max": "MAX"}
        links = "".join(f"<a class=go rel=noreferrer href='{escape(m.url, quote=True)}'>Продолжить в {labels.get(str(m.platform), str(m.platform).upper())}</a>"
                        for m in destination.messengers)
        if not links:
            return _message(503, "У этого бизнеса пока нет доступного мессенджера для записи")
        return 200, entry.page("Запись", f"<h1>Выберите удобный мессенджер</h1>{links}"), ""

    def event(self, slug: str, query: Mapping[str, str]) -> Page:
        """``/e/{slug}`` leads to the published site page of the event, the one owner of web registration."""
        from application.public_site.event_landing_registry import EventLandingRegistry

        try:
            event = pe.by_slug(pe.replay(self._facts("event_series@v1")), slug)
        except ValueError:
            return _message(404, "Мероприятие не найдено")
        if event.status != "published":
            return _message(410, "Мероприятие отменено")
        try:
            state = EventLandingRegistry(event_store=self._store, idempotency_store=None).get(
                tenant_id=self._tenant, business_id=event.business_id, event_id=event.event_id)
            published = state.is_published
        except KeyError:
            published = False
        site = env_str("BAI_PUBLIC_SITE_URL", "").strip().rstrip("/")
        if not published or not site.startswith("https://"):
            return _message(200, event.title, f"Начало {event.local_start_label()}. Регистрация в боте: /event_register {event.slug} | имя | email")
        params = {"event_tenant": self._tenant, "event_business": event.business_id, "event_id": event.event_id}
        params.update({k: str(query[k])[:n] for k, n in (("source", 160), ("campaign_ref", 200)) if query.get(k)})
        return 302, "", f"{site}/?" + "&".join(f"{quote(str(k), safe='')}={quote(str(v), safe='')}" for k, v in params.items())


__all__ = ["SOURCE", "PublicWebIngress"]
