"""Scheduled business work: reminders, event series, sales follow-ups, AI drafts and the advertising spend guard.

Port of the ClientPlatform ``dispatch_runtime``/``scheduler``/``sales_ai``/``ad_publication_worker`` ticks. The loop only
reads facts to find due work and hands each job to DecisionCore; it never sends, writes or calls a provider itself.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

from application.business_flows import ad_spend_guard as sg
from application.business_flows import admin as ad
from application.business_flows import automation_policy as ap
from application.business_flows import bookings as bk
from application.business_flows import event_notifications as en
from application.business_flows import event_series as es
from application.business_flows import sales as sl
from application.business_flows import sales_ai as sa
from application.business_flows import sales_followups as sf
from application.business_flows.followup_execution import booking_conversion_projection
from application.business_flows.projection import (
    bookings_business_scope_required,
    bookings_facts,
    flow_payloads,
    stable_id,
)
from application.organization.registry import active_businesses, business_timezone
from config.env_flags import env_bool, env_csv, env_int, env_str

_LOG = logging.getLogger(__name__)
AUTOMATION_ENV = "BAI_BUSINESS_AUTOMATION_ENABLED"  # default OFF: without it nothing is sent on a schedule
WATCH_ENV = "BAI_RESOURCE_ALERT_CHAT_IDS"  # operator chats of the resource monitor; empty = no monitor
AI_DRAFTS_PER_TICK = 1  # donor claim limit: one model request per tick


def due_jobs(event_store: Any, *, tenant_id: str, business_id: str, now_ms: int) -> Iterator[dict[str, str]]:
    """Work that is due now in one business. Marketing messages also need the owner's effective automation policy."""
    def facts(kind: str, scope: str | None = business_id) -> list[dict[str, Any]]:
        return flow_payloads(event_store, tenant_id=tenant_id, event_type=kind, business_id=scope)

    scoped = bookings_business_scope_required()
    admin, series = facts("business_admin@v1"), es.expand(facts("event_series@v1"))
    policies, tz = ap.replay(admin), business_timezone(event_store, tenant_id=tenant_id, business_id=business_id)

    def allowed(channel: str) -> bool:
        return ap.check(policies, "followup", channel=channel, now_ms=now_ms, timezone_name=tz)[0] == "allow"

    auths = [sg.with_status(series, x) for x in sg.authorizations_replay([p for p in series if p.get("business_id") == business_id]).values()]
    if sg.active_ids(auths, limit=1):  # stops overspend first, before any message work
        yield {"action": "event_series@v1", "op": "spend_guard"}
    elif sg.due_operation(sg.ops_replay(series), datetime.fromtimestamp(now_ms / 1000, tz=UTC)):
        yield {"action": "event_series@v1", "op": "spend_process"}
    if notices := en.due_event_notices(series, business_id=business_id,
                                       now=datetime.fromtimestamp(now_ms / 1000, tz=UTC)):
        yield {"action": "event_series@v1", "op": "pub_notices", "key": stable_id("due", *[n["key"] for n in notices])}
    if scoped:
        booked = bookings_facts(facts("bookings@v1", None), business_id=business_id)
        slots = bk.replay(booked)
        if due := bk.due_reminders(slots, now_ms=now_ms, sent=bk.sent_reminders(booked)):
            yield {"action": "bookings@v1", "op": "dispatch", "key": stable_id("due", *[(s.slot_id, m, s.revision) for s, m, _ in due])}
        offer = ad.replay(admin).settings.get("offer_url", "")
        if allowed("telegram") and (messages := es.due_messages(es.replay(series), slots, now_ms=now_ms, offer_url=offer)):
            yield {"action": "event_series@v1", "op": "dispatch", "key": stable_id("due", *[m["key"] for m in messages])}
    sales = facts("sales_pipeline@v1")
    leads = booking_conversion_projection(event_store, {"tenant_id": tenant_id, "business_id": business_id}, sl.replay(sales))
    ready = [lead for lead in sf.due(leads, now_ms=now_ms) if allowed(lead.source)]
    if ready:  # the handler sends only through the channels the owner's policy allows
        yield {"action": "sales_pipeline@v1", "op": "followup_dispatch", "arg": "channels=" + ",".join(sorted({x.source for x in ready})),
               "key": stable_id("due", *sorted(x.followup_id for x in ready))}
    provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
    capture = sa.capture_context(admin, business_id, provider)
    if capture:
        attempted = {(p.get("lead_id"), p.get("ai_source_digest")) for p in sales if p.get("ai_source_digest")}
        fresh = (lead for lead in leads.leads.values() if lead.stage not in sf.CLOSED
                 and (receipt := sa.latest_customer_evidence(sales, lead.lead_id, capture=capture)[1])
                 and (lead.lead_id, receipt) not in attempted)
        for _, lead in zip(range(AI_DRAFTS_PER_TICK), fresh, strict=False):
            yield {"action": "sales_pipeline@v1", "op": "ai", "arg": lead.lead_id}


class BusinessAutomationLoop:
    """Ticks inside the existing messenger process; one failing job or business never blocks the others."""

    def __init__(self, *, tenant_id: str, event_store: Any, run: Callable[[Any], Any]) -> None:
        self._tenant, self._store, self._run = tenant_id, event_store, run
        self._next = self._next_watch = 0.0
        self._repeats: dict[tuple[str, ...], tuple[float, float]] = {}  # undelivered work -> (not before, delay)
        self.health: dict[str, Any] = {"jobs": 0, "failed": 0, "last_tick_ms": 0, "last_error": ""}

    def _watch(self) -> Iterator[dict[str, str]]:
        """The platform itself, not one business: limits, generation services and balance, for the operator."""
        operator = next(iter([*env_csv("ADMIN_USER_IDS"), *env_csv("ADMIN_IDS")]), "")
        if operator and env_csv(WATCH_ENV) and env_str("VISUAL_GATEWAY_URL", "").strip() and time.monotonic() >= self._next_watch:
            self._next_watch = time.monotonic() + max(60, env_int("BAI_RESOURCE_WATCH_INTERVAL_S", 300))
            yield {"action": "business_admin@v1", "op": "platform_watch", "business_id": "", "user_id": operator}

    def _jobs(self, now_ms: int) -> Iterator[dict[str, str]]:
        yield from self._watch()
        for business in active_businesses(self._store, tenant_id=self._tenant):
            actor = ap.schedule_actor(self._store, tenant_id=self._tenant, business_id=business)
            if not actor:
                continue
            try:
                for job in due_jobs(self._store, tenant_id=self._tenant, business_id=business, now_ms=now_ms):
                    yield {**job, "business_id": business, "user_id": actor}
            except Exception as exc:
                self._failed(exc, business)

    @staticmethod
    def _identity(job: dict[str, str]) -> tuple[str, ...]:
        return tuple(job.get(k, "") for k in ("business_id", "action", "op", "arg", "key"))

    def _waiting(self, job: dict[str, str], now: int) -> bool:
        """Exactly the same undelivered work is retried after 1, 2, 4 ... 60 minutes; new work and spend control never wait."""
        if "key" not in job:
            return False
        not_before, delay = self._repeats.get(self._identity(job), (0, 60_000))
        if now < not_before:
            return True
        self._repeats[self._identity(job)] = (now + delay, min(delay * 2, 3_600_000))
        return False

    def _failed(self, exc: Exception, where: str) -> None:
        self.health["failed"] += 1
        self.health["last_error"] = type(exc).__name__
        _LOG.exception("business automation failed: %s", where)

    def tick(self, *, now_ms: int | None = None) -> int:
        """Run the due jobs once per interval; returns how many were decided and executed."""
        from interfaces.telegram.runtime.telegram_runtime_worldstate_builder import build_system_world_state

        if not env_bool(AUTOMATION_ENV, False) or time.monotonic() < self._next:
            return 0
        self._next = time.monotonic() + max(15, env_int("BAI_BUSINESS_AUTOMATION_INTERVAL_S", 60))
        now, done = int(time.time() * 1000) if now_ms is None else now_ms, 0
        jobs = list(self._jobs(now))
        self._repeats = {k: v for k, v in self._repeats.items() if k in {self._identity(x) for x in jobs}}
        for job in jobs:
            if self._waiting(job, now):
                continue
            try:
                outcome = self._run(build_system_world_state(purpose="business_automation", tenant_id=self._tenant,
                                                             meta={"job": job}, now_ms=now))
                if not getattr(outcome, "ok", False):
                    raise RuntimeError(str(getattr(outcome, "error", "") or "automation_job_rejected"))
                done += 1
            except Exception as exc:
                self._failed(exc, f"{job['business_id']} {job['action']} {job['op']}")
        self.health.update(jobs=self.health["jobs"] + done, last_tick_ms=now)
        return done


__all__ = ["AUTOMATION_ENV", "BusinessAutomationLoop", "due_jobs"]
