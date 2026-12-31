"""Verified owner commercial API; uses the canonical order/invoice/offer owners."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import contextmanager, suppress
from dataclasses import asdict
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Query, Request, Response

from adapters.api.fastapi.router_support import business_owner_scope, json_body
from application.business_flows.projection import flow_payloads, legacy_quarantine, legacy_quarantine_enabled
from application.commerce.phase18_commercial_access import commercial_payment_projection
from application.commerce.phase18_commercial_order import (
    COMMERCIAL_ORDER_KINDS,
    OFFERING_ORDER_KIND,
    commercial_invoice_snapshot,
    priced_business_offering,
)
from config.env_flags import env_bool

CANON_PHASE18_COMMERCIAL_OWNER_API = True

@contextmanager
def _commercial_scope_errors(not_found, *, conflict=False):
    """Preserve each route's explicit error vocabulary, one commercial lookup/conflict boundary."""
    try:
        yield
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=not_found) from exc
    except ValueError as exc:
        if not conflict:
            raise
        raise HTTPException(status_code=409, detail=str(exc)) from exc

def _commercial_order_rows(purchases, tenant, business, *, checkout, paid_access):
    return [_order_status(purchases, tenant, business, order.order_id, checkout=checkout, paid_access=paid_access)
            for order in purchases.orders.list_for_business(tenant_id=tenant, business_id=business)
            if order.order_kind in COMMERCIAL_ORDER_KINDS]

def _partner_candidate(business, row):
    from application.partner.growth_advisory import PartnerOpportunity

    allowed = {"partner_id", "name", "topics", "audience_summary", "recent_topic",
               "followers", "contact_basis", "contact_value", "source_url", "competitor"}
    if not isinstance(row, dict) or not set(row) <= allowed:
        raise ValueError("partner_candidate_fields_invalid")
    return PartnerOpportunity(business_id=business, **{**row, "topics": tuple(row.get("topics") or ())})

def qualification_history(purchases, checkout, paid_access, tenant, business, *, now_ms=None, leads=None, orders=None, calibration_history=None):
    """Same canonical, read-only qualification evidence used by preview and draft admission."""
    from advisory.funnel_intelligence.advisory import buyer_qualification_history

    if calibration_history is None:
        calibration_history = purchases.leads.commercial_history(tenant_id=tenant, business_id=business, include_known_creation=True)
    if leads is None:
        leads = [lead for lead, _, _ in calibration_history[0]]
    if orders is None:
        orders = _commercial_order_rows(purchases, tenant, business, checkout=checkout, paid_access=paid_access)
    return buyer_qualification_history(leads, [{**o, "provider_verified": o["strict_capture_verified"]} for o in orders], now_ms=now_ms if now_ms is not None else time.time_ns() // 1_000_000,
        proof_available=checkout is not None, scope={"tenant_id": tenant, "business_id": business}, calibration_history=calibration_history)

def qualification_draft_current(purchases, checkout, paid_access, tenant, business, payload):
    """Fail closed on any changed cohort, plan parameter, scope, or unavailable proof."""
    return isinstance(payload, dict) and any(payload == {**proposal["payload"], "draft_only": True}
        for proposal in qualification_history(purchases, checkout, paid_access, tenant, business)["experiment_proposals"])

def register_business_workspace_commercial_routes(*, router: APIRouter, auth_bundle, purchases, checkout=None, context_reader=None, settlement=None, partner_registry=None, provider_handlers=None, scene_agent=None, event_store=None, paid_access=None, visual_asset_reader=None):
    def scope(request, *, current_owner=False, order_bound=False):
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        orders = getattr(purchases, "orders", None)
        if order_bound and orders is None:
            raise HTTPException(503, "commercial_order_authority_unconfigured")
        if (current_owner and event_store is not None) or (orders is not None and any(
                order.order_kind == OFFERING_ORDER_KIND for order in orders.list_for_business(tenant_id=tenant, business_id=business))):
            require_current_owner(principal, tenant, business)
        return tenant, business

    def require_current_owner(principal, tenant, business):
        from application.organization.projector import active_businesses
        from core.admin.roles_read_model import platform_admin, roles_for_user
        from core.users.roles import permissions_for

        actor = str(getattr(principal, "actor_id", "") or getattr(principal, "subject", "") or "")
        if (event_store is None or business not in active_businesses(event_store, tenant_id=tenant)
                or "business_manage" not in permissions_for(is_platform_admin=platform_admin(actor), roles=roles_for_user(event_store, tenant_id=tenant, user_id=actor, business_id=business, strict_business=True))):
            raise HTTPException(403, "commercial_scope_access_denied")

    def creative_owner_scope(request, *, allow_unactivated_preview=False):
        from application.organization.projector import durable_experiment_owner

        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane")
        actor = str(principal.actor_id or "")
        if not actor or actor != principal.subject or principal.metadata.get("principal_kind") != "user":
            raise HTTPException(403, "commercial_scope_access_denied")
        if durable_experiment_owner(event_store, tenant, business, actor):
            return tenant, business, actor
        if allow_unactivated_preview and event_store is not None and principal.metadata.get("session_kind") == "owner_onboarding":
            from adapters.api.fastapi.public_site_routes import verified_owner_oauth_session
            from application.organization.projector import OrganizationProjector
            from core.admin.roles_read_model import role_grants

            if business not in OrganizationProjector(event_store).business_ids(tenant_id=tenant) and not role_grants(event_store, tenant_id=tenant):
                policy = getattr(getattr(auth_bundle, "auth_policy", None), "api_key_policy", None)
                with suppress(PermissionError):
                    if verified_owner_oauth_session(request=request, policy=policy, principal=principal, business_id=business):
                        return tenant, business, actor
        raise HTTPException(403, "commercial_scope_access_denied")

    @router.get("/business-workspace/commercial/services", tags=["business-workspace"])
    def service_operations(request: Request, offer_page: int = Query(0, ge=0, le=10000), slot_page: int = Query(0, ge=0, le=10000), slot_id: str | None = Query(None, min_length=1, max_length=200)):
        from application.business_flows import bookings, catalog
        from application.business_flows.owner_booking_journey import booking_reminder_review, booking_slot_view
        from application.business_flows.projection import flow_rows
        from application.organization.projector import durable_experiment_owner
        from application.organization.registry import business_timezone
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        require_current_owner(principal, tenant, business)
        def facts(kind):
            return [p for _, p in flow_rows(event_store, tenant_id=tenant, business_id=business, event_type=kind, strict=True)]
        admin_facts = facts("business_admin@v1")
        offers = catalog.booking_offerings(catalog.replay(admin_facts))
        rows = []
        for o in offers[offer_page*50:(offer_page+1)*50]:
            row = {"id": o.offering_id, "title": o.title, "format": o.fmt, "quote": None}
            try:
                row["quote"] = priced_business_offering(admin_facts, tenant_id=tenant, business_id=business, offering_id=o.offering_id)
            except ValueError as exc:
                row["quote_unavailable_reason"] = str(exc)
            rows.append(row)
        booking_facts=facts("bookings@v1")
        now_ms = time.time_ns() // 1_000_000
        all_slots = bookings.replay(booking_facts); slots = [slot for slot in bookings.upcoming(all_slots, now_ms=now_ms) if slot.status in {"open", "booked"}]
        from runtime.business_autonomy.provider_sync_history import ProviderSyncHistory
        reminder_review = booking_reminder_review(event_store, tenant, business, slots[slot_page*50:(slot_page+1)*50], booking_facts, now_ms=now_ms,
            read_history=lambda **scope: ProviderSyncHistory().find_for_queue_jobs(**scope))
        require_current_owner(principal, tenant, business)
        return {"tenant_id": tenant, "business_id": business, "booking_time_zone": business_timezone(event_store, tenant_id=tenant, business_id=business),
                "offer_page": offer_page, "slot_page": slot_page, "view_revision": sha256(json.dumps([[o.offering_id,o.title,o.fmt] for o in offers]+[[s.slot_id,s.starts_at_ms,s.revision,s.status,s.duration_min] for s in slots],separators=(",",":")).encode()).hexdigest(), "slot_readback": booking_slot_view(all_slots[slot_id],booking_facts) if slot_id in all_slots else None, "offers_total": len(offers), "slots_total": len(slots), "booked_total": sum(s.status == "booked" for s in slots),
                "offerings": rows, "slots": [booking_slot_view(s,booking_facts) for s in slots[slot_page*50:(slot_page+1)*50]], "reminder_review": reminder_review, "action":{"tenant_id":tenant,"business_id":business,"actor_id":str(principal.actor_id or principal.subject or "")} if durable_experiment_owner(event_store,tenant,business,str(principal.actor_id or principal.subject or "")) else None}

    @router.post("/business-workspace/commercial/advertising/creatives/prepare", tags=["business-workspace"])
    async def prepare_ad_creatives(request: Request):
        """Authenticated image/video creative variants; never generate or spend."""
        from application.visual_creative_semantics.phase18_advertising_studio import (
            prepare_advertising_creatives,
        )
        _, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        body = await json_body(request)
        required = {"campaign_id", "headline", "description", "brand_context",
                    "campaign_goal", "kind", "formats"}
        if not isinstance(body, dict) or not required <= set(body) <= required | {"country_code", "use_ai", "commercial_scope"}:
            raise HTTPException(status_code=422, detail="advertising_brief_fields_invalid")
        if not isinstance(body.get("formats"), list):
            raise HTTPException(status_code=422, detail="advertising_formats_invalid")
        if not all(isinstance(body.get(k), str) and body[k].strip() for k in ("headline", "description")):
            raise HTTPException(status_code=422, detail="advertising_brief_invalid")
        use_ai = body.get("use_ai", False)
        if type(use_ai) is not bool:
            raise HTTPException(status_code=422, detail="advertising_ai_selection_invalid")
        inputs = dict(tenant_id=tenant, business_id=business, campaign_id=body["campaign_id"],
                      headline=body["headline"], description=body["description"],
                      brand_context=body["brand_context"], campaign_goal=body["campaign_goal"],
                      kind=body["kind"], formats=tuple(body["formats"]), country_code=body.get("country_code", ""))
        try:
            if "commercial_scope" in body:
                from application.business_flows import catalog, projection
                from contracts.product_contract import CommercialScope

                selection = CommercialScope.from_mapping(body["commercial_scope"])
                if creative_owner_scope(request)[:2] != (tenant, business) or (selection.tenant_id, selection.business_id) != (tenant, business):
                    raise HTTPException(403, "commercial_scope_access_denied")
                if use_ai:
                    raise ValueError("scoped_promotion_ai_not_configured")
                catalogue = catalog.replay(projection.flow_payloads(event_store, tenant_id=tenant, business_id=business, event_type="business_admin@v1"))
                selection, selected = catalog.resolve_commercial_scope(catalogue, selection)
                selected_facts = [asdict(o) for o in selected]
                snapshot = sha256(json.dumps(selected_facts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                variants = tuple(item for offer in selected_facts or [None] for item in prepare_advertising_creatives(**{
                    **inputs, **({"headline": offer["title"], "description": offer["description"] or offer["title"]} if offer else {}),
                    "commercial_selection": {"scope": asdict(selection), "offering": offer, "snapshot_fingerprint": snapshot},
                }))
            else:
                variants = prepare_advertising_creatives(**inputs)
        except (TypeError, ValueError, AttributeError) as exc:
            raise HTTPException(status_code=422, detail="advertising_brief_invalid") from exc
        if creative_owner_scope(request, allow_unactivated_preview=not use_ai and "commercial_scope" not in body)[:2] != (tenant, business):
            raise HTTPException(403, "business_workspace_scope_changed")
        return {"tenant_id": tenant, "business_id": business,
                "draft_only": True, "generation_submitted": False,
                "campaign_launched": False, "spend_authorized": False,
                "ai_scene_status": "unavailable" if use_ai else "not_requested",
                "creatives": [asdict(item) for item in variants]}

    def image_receipts(request):
        from application.business_flows import creative_winner
        if not env_bool("BAI_AD_CREATIVE_LIBRARY_ENABLED", False) or event_store is None or visual_asset_reader is None:
            raise HTTPException(status_code=404, detail="ad_creative_library_disabled")
        tenant, business, member = creative_owner_scope(request)
        facts = flow_payloads(event_store, tenant_id=tenant, business_id=business, event_type="event_series@v1")
        return tenant, business, creative_winner.owner_image_receipts(facts, member)

    @router.get("/business-workspace/commercial/advertising/creatives/library", tags=["business-workspace"])
    async def ad_creative_library(request: Request):
        """P2-46: read-only library of generated visuals and creative trials (default OFF)."""
        from application.business_flows import creative_growth_outcomes, creative_trials, creative_winner
        from shared.env_access import env_str

        if not env_bool("BAI_AD_CREATIVE_LIBRARY_ENABLED", False) or event_store is None:
            raise HTTPException(status_code=404, detail="ad_creative_library_disabled")
        tenant, business, member = creative_owner_scope(request)
        visuals = flow_payloads(event_store, tenant_id=tenant, business_id=business, event_type="event_series@v1")
        trials = flow_payloads(event_store, tenant_id=tenant, business_id=business, event_type="business_admin@v1")
        images = creative_winner.owner_image_receipts(visuals, member) if visual_asset_reader is not None else {}
        library = creative_winner.library(visual_facts=visuals, trial_facts=trials)
        observations = creative_growth_outcomes.read_library_observations(creative_trials.replay(trials), event_store,
            scope={"tenant_id": tenant, "business_id": business}, base_url=env_str("PUBLIC_BASE_URL", ""), now_ms=time.time_ns() // 1_000_000)
        for trial in library["trials"]:
            trial["promotion_observation"] = observations[trial["trial_id"]]
        if creative_owner_scope(request) != (tenant, business, member):
            raise HTTPException(403, "business_workspace_scope_changed")
        return {"tenant_id": tenant, "business_id": business, **library,
                "owned_images": [{"receipt_id": r.id, "title": r.request_text, "status": r.status}
                                 for r in images.values()]}

    @router.get("/business-workspace/commercial/advertising/creatives/library/{receipt_id}/download", tags=["business-workspace"])
    async def download_owned_image(receipt_id: str, request: Request):
        tenant, business, images = image_receipts(request)
        receipt = images.get(receipt_id)
        if receipt is None:
            raise HTTPException(status_code=404, detail="visual_receipt_not_found")
        def verify_receipt():
            current_tenant, current_business, current = image_receipts(request)
            if (tenant, business) != (current_tenant, current_business) or current.get(receipt_id) != receipt:
                raise HTTPException(status_code=404, detail="visual_receipt_not_found")

        def read_current():
            from application.business_flows.sales_ai import authorization_serialization
            with authorization_serialization(event_store, tenant, shared=True):
                verify_receipt()
                result = visual_asset_reader(job_id=receipt.source_job_id, tenant_id=tenant)
                verify_receipt()
                return result
        try:
            data, mime = await asyncio.to_thread(read_current)
        except (ValueError, RuntimeError, OSError, TimeoutError) as exc:
            raise HTTPException(status_code=409, detail="visual_asset_unavailable") from exc
        verify_receipt()
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime)
        if not ext or not data or len(data) > 10_000_000:
            raise HTTPException(status_code=409, detail="visual_asset_unavailable")
        return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store",
                        "Content-Disposition": f'attachment; filename="creative-{receipt_id}.{ext}"',
                        "X-Content-Type-Options": "nosniff"})

    @router.get("/business-workspace/commercial/ad-spend/confirmed", tags=["business-workspace"])
    async def confirmed_ad_spend(request: Request):
        """P3-38: ad spend only from provider readouts recorded by the executor (never owner-entered numbers)."""
        from application.business_flows import ad_spend_guard as sg
        from application.business_flows import event_series as es

        if not env_bool("BAI_CONFIRMED_AD_SPEND_ENABLED", False) or event_store is None:  # default OFF
            raise HTTPException(status_code=404, detail="confirmed_ad_spend_disabled")
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        spend = sg.confirmed_spend(es.expand(flow_payloads(event_store, tenant_id=tenant, event_type="event_series@v1")), business_id=business)
        return {"tenant_id": tenant, "business_id": business, **spend,
                "sync_action": {"endpoint": "/actions/execute", "action_type": "event_series@v1", "op": "spend_sync",
                                "tenant_id": tenant, "business_id": business,
                                "actor_id": str(getattr(principal, "actor_id", "") or getattr(principal, "subject", "") or "")}}

    @router.get("/business-workspace/commercial/leads", tags=["business-workspace"])
    async def list_commercial_leads(request: Request, notes_for: str | None = Query(None, min_length=1, max_length=200), notes_page: int = Query(0, ge=0, le=10000), notes_revision: int | None = Query(None, ge=0)):
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        work = env_bool("BAI_LEAD_WORK_ENABLED", False) and principal.actor_id == principal.subject and principal.metadata.get("principal_kind") == "user"  # D1, default OFF
        if work:
            require_current_owner(principal, tenant, business)
        notes = getattr(purchases.leads, "notes", None) if work else None
        from security.payload_redaction import PayloadRedactor
        redactor = PayloadRedactor()
        def safe_notes(lead_id, **kwargs):
            return [{**note,"text":redactor.redact(note["text"])} for note in notes(tenant_id=tenant, business_id=business, lead_id=lead_id, **kwargs)] if callable(notes) else []
        if notes_for is not None:
            if not work or not callable(notes):
                raise HTTPException(403, "commercial_lead_notes_owner_required")
            if notes_revision is None:
                raise HTTPException(422, "commercial_lead_notes_revision_required")
            with _commercial_scope_errors("commercial_lead_not_found", conflict=True):
                rows = safe_notes(notes_for, limit=21, offset=notes_page*20, expected_updated_at_ms=notes_revision)
                require_current_owner(principal, tenant, business)
                return {"tenant_id":tenant,"business_id":business,"lead_id":notes_for,"note_revision":notes_revision,"page":notes_page,"notes":rows[:20],"more":len(rows)>20}
        payload = {"leads": [
            {
                **{field: getattr(lead, field) for field in ("lead_id", "customer_id", "conversation_id", "channel", "source", "updated_at_ms")},
                "sales_stage": lead.status, "lifecycle_status": lead.lifecycle_status.value,
                **({"assignee": lead.assignee, "next_contact_at_ms": lead.next_contact_at_ms, "next_contact_action": lead.next_contact_action,
                    "notes": safe_notes(lead.lead_id, limit=5)} if work else {}),
            }
            for lead in purchases.leads.list_for_business(tenant_id=tenant, business_id=business)
            if lead.customer_id and lead.conversation_id and lead.channel
        ]}
        can_followup = provider_handlers is not None and "provider_control_plane" in tuple(getattr(principal, "scopes", ()) or ())
        if work or can_followup:
            from application.lead.registry import crm_assignable_members
            from application.organization.registry import business_timezone
            payload["work"] = {"endpoint": "/actions/execute", "action_type": "sales_pipeline@v1", "tenant_id": tenant,
                               "business_id": business, "actor_id": str(getattr(principal, "actor_id", "") or getattr(principal, "subject", "") or ""),
                               "ops": (["crm_take", "crm_assign", "crm_note", "crm_stage", "crm_next"] if work else []) + (["crm_followup"] if can_followup else []),
                               "stages": ["new", "contacted", "qualified", "offer_presented", "won", "lost", "do_not_contact"],
                               "assignees": crm_assignable_members(event_store, tenant, business) if work else {},
                               "business_timezone": business_timezone(event_store, tenant_id=tenant, business_id=business) if work else None}
        if work:
            require_current_owner(principal, tenant, business)
        return payload

    @router.get("/business-workspace/commercial/ad-cabinet", tags=["business-workspace"])
    async def read_ad_cabinet(request: Request):
        from application.business_flows import ad_spend_guard as sg
        from application.business_flows import event_series as es

        store = getattr(provider_handlers, "customer_event_store", None)
        if not sg.cabinet_refresh_enabled() or store is None:
            raise HTTPException(status_code=404, detail="ad_cabinet_refresh_disabled")
        tenant, business = scope(request)
        facts = es.expand(flow_payloads(store, tenant_id=tenant, event_type="event_series@v1"))
        return {"tenant_id": tenant, "business_id": business,
                "cabinet": sg.cabinet_view(facts, business_id=business),
                "sync_action": {"endpoint": "/actions/execute", "action_type": "event_series@v1",
                                "op": "spend_sync", "business_id": business},
                "mutations_allowed": False}

    @router.get("/business-workspace/sales/legacy-quarantine", tags=["business-workspace"])
    async def read_legacy_sales_quarantine(request: Request):
        store = getattr(provider_handlers, "customer_event_store", None)
        if not legacy_quarantine_enabled() or store is None:
            raise HTTPException(status_code=404, detail="sales_legacy_quarantine_disabled")
        tenant, business = scope(request)
        facts = flow_payloads(store, tenant_id=tenant, event_type="sales_pipeline@v1")
        # Legacy records have no trustworthy business identity. Never leak
        # their opaque lead IDs into a business-specific owner workspace.
        pending = legacy_quarantine(facts)
        return {"tenant_id": tenant, "business_id": business,
                "quarantined_count": len(pending),
                "quarantined": [],
                "action_type": "sales_pipeline@v1", "op": "legacy_attribute",
                "migration_requires_tenant_admin_review": True,
                "reason": "legacy_sales_business_ownership_unverified"}

    @router.post("/business-workspace/commercial/partner-opportunities/prepare", tags=["business-workspace"])
    async def prepare_partner_campaign_proposal(request: Request):
        """Generate an owner-reviewable proposal, never dispatch partner outreach."""
        from application.partner.growth_advisory import prepare_partner_proposal

        tenant, business = scope(request, current_owner=True)
        if partner_registry is None:
            raise HTTPException(status_code=503, detail="canonical_partner_owner_unavailable")
        body = await json_body(request)
        if set(body) != {
            "candidate", "business_name", "offering", "campaign_topic", "target_url",
        }:
            raise HTTPException(status_code=422, detail="partner_proposal_fields_invalid")
        try:
            candidate = _partner_candidate(business, body["candidate"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="partner_candidate_fields_invalid" if str(exc) == "partner_candidate_fields_invalid" else "partner_proposal_invalid") from exc
        try:
            partner = partner_registry.get(
                tenant_id=tenant, business_id=business,
                partner_id=candidate.partner_id,
            )
            draft = prepare_partner_proposal(
                partner=partner, candidate=candidate,
                business_name=body["business_name"], offering=body["offering"],
                campaign_topic=body["campaign_topic"], target_url=body["target_url"],
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="partner_proposal_invalid") from exc
        except (LookupError, PermissionError) as exc:
            raise HTTPException(status_code=404, detail="partner_not_available") from exc
        scope(request, current_owner=True)
        return {"tenant_id": tenant, "business_id": business, "proposal": asdict(draft), "outbound_sent": False, "advisory_only": True}

    @router.post("/business-workspace/commercial/partner-opportunities/rank", tags=["business-workspace"])
    async def rank_partner_opportunities(request: Request):
        """Owner-scoped partner shortlist with no outbound or new partner owner."""
        tenant, business = scope(request, current_owner=True)
        if partner_registry is None:
            raise HTTPException(status_code=503, detail="canonical_partner_owner_unavailable")
        body = await json_body(request)
        if set(body) != {"candidates", "audience_terms"}:
            raise HTTPException(status_code=422, detail="partner_ranking_fields_invalid")
        candidates = body["candidates"]
        terms = body["audience_terms"]
        if (not isinstance(candidates, list) or len(candidates) > 100
                or not isinstance(terms, list) or len(terms) > 48
                or any(not isinstance(term, str) or len(term) > 100 for term in terms)):
            raise HTTPException(status_code=422, detail="partner_ranking_batch_invalid")
        try:
            rows = [_partner_candidate(business, row) for row in candidates]
            ranked = partner_registry.assess_growth_opportunities(
                tenant_id=tenant, business_id=business,
                candidates=tuple(rows), audience_terms=tuple(terms),
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="partner_candidate_invalid") from exc
        except (LookupError, PermissionError) as exc:
            raise HTTPException(status_code=404, detail="canonical_partner_not_found") from exc
        scope(request, current_owner=True)
        return {
            "tenant_id": tenant, "business_id": business,
            "advisory_only": True, "outbound_sent": False,
            "ranking": [asdict(value) for value in ranked],
        }

    @router.get("/business-workspace/commercial/funnel-metrics", tags=["business-workspace"])
    async def commercial_funnel_metrics(request: Request, overdue_page: int = Query(0, ge=0, le=10000), overdue_revision: str | None = Query(None, pattern="^[0-9a-f]{64}$"), growth_history_page: int = Query(0, ge=0, le=10000), growth_history_revision: str | None = Query(None, pattern="^[0-9a-f]{64}$"), growth_capture_fact: str | None = Query(None, min_length=1, max_length=256), growth_capture_page: int = Query(0, ge=0, le=10000)):
        """Read-only donor sales metrics from canonical Lead/Order/Invoice truth."""
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        if event_store is not None:
            require_current_owner(principal, tenant, business)
        if set(request.query_params) - {"overdue_page", "overdue_revision", "growth_history_page", "growth_history_revision", "growth_capture_fact", "growth_capture_page"} or any(len(request.query_params.getlist(k)) != 1 for k in request.query_params) or (overdue_page and overdue_revision is None) or ((growth_history_page or growth_capture_fact) and growth_history_revision is None) or ("growth_capture_page" in request.query_params and not growth_capture_fact):
            raise HTTPException(422, "overdue_review_cursor_invalid")
        from advisory.funnel_intelligence.advisory import mature_funnel_loss

        history, known_births = purchases.leads.commercial_history(tenant_id=tenant, business_id=business, include_known_creation=True)
        leads, losses = [lead for lead, _, _ in history], {}
        statuses: dict[str, int] = {}
        due, due_leads, now_ms = {}, [], time.time_ns() // 1_000_000
        for lead, loss, _ in history:
            if lead.customer_id and lead.conversation_id and lead.channel:
                stage = str(lead.status or "new")
                if loss:
                    prior, prior_fact, fact_id, at, observed = loss
                    confirmed = bool(fact_id and 0 < at <= observed <= now_ms)
                    losses.setdefault(prior if confirmed else "unknown", []).append({"lead_id": lead.lead_id, "channel": lead.channel, "archived": lead.lifecycle_status.value == "archived", "prior_stage_fact_id": prior_fact if confirmed else None,
                        "fact_id": fact_id if confirmed else None, "lost_at_ms": at if confirmed else None})
                statuses[stage] = statuses.get(stage, 0) + 1
                if (lead.lifecycle_status.value == "active" and stage in {"new", "contacted", "qualified", "offer_presented"}
                        and lead.next_contact_at_ms is not None and lead.next_contact_at_ms <= now_ms):
                    due[stage] = due.get(stage, 0) + 1
                    due_leads.append(lead)
        orders = _commercial_order_rows(purchases, tenant, business, checkout=checkout, paid_access=paid_access)
        priority = sorted(due_leads, key=lambda lead: (-due[lead.status or "new"], lead.next_contact_at_ms, lead.lead_id))
        revision = sha256(json.dumps([tenant, business, [(lead.lead_id, lead.updated_at_ms, lead.status, lead.next_contact_at_ms, lead.next_contact_action) for lead in priority]], separators=(",", ":")).encode()).hexdigest()
        if (overdue_revision is not None and overdue_revision != revision) or (overdue_page and overdue_page * 20 >= len(priority)):
            raise HTTPException(409, "overdue_review_changed")
        lead_reviews = []
        for lead in priority[overdue_page*20:(overdue_page+1)*20]:
            origin_reader = getattr(context_reader, "inquiry_origin", None)
            origin = origin_reader(tenant_id=tenant, business_id=business, lead_id=lead.lead_id,
                customer_id=lead.customer_id, order_created_at_ms=now_ms) if callable(origin_reader) else {}
            products = sorted({(kind, order[key]) for order in orders if order["lead_id"] == lead.lead_id and order["customer_id"] == lead.customer_id
                for kind, key in (("program", "program_id"), ("offering", "offering_id")) if isinstance(order.get(key), str) and order[key]})
            lead_reviews.append({"lead_id": lead.lead_id, "stage": lead.status or "new", "channel": lead.channel,
                "due_at_ms": lead.next_contact_at_ms, "next_contact_action": lead.next_contact_action, "origin_status": origin.get("status", "unavailable"),
                "product_refs_from_orders": [{"kind":kind,"id":identifier} for kind,identifier in products], "review_only": True, "outreach_authorized": False})
        verified = {order["invoice_id"]: order for order in orders if order["provider_verified"]}.values()
        gross, legacy, eligible, legacy_eligible = {}, {}, {}, {}
        review: dict[str, dict] = {}
        for order in orders:
            if order["current_payment_eligible"]:
                continue
            if order["status"] not in {"active", "fulfilled"} or order["invoice_status"] in {"void", "credited", "uncollectible"}:
                reason = "closed_order_or_invoice"
            elif not order["provider_verified"]:
                reason = order["payment_readiness_reason"] if order["payment_readiness_reason"]=="invoice_recovery_required" else "payment_unverified" if order["paid_minor"] else "payment_pending"
            else:
                reason = order["payment_readiness_reason"]
            group = review.setdefault(reason, {"order_ids": [], "verified_minor_by_currency": {}})
            group["order_ids"].append(order["order_id"])
            if order["strict_capture_verified"]:
                totals, currency = group["verified_minor_by_currency"], order["currency"]
                totals[currency] = totals.get(currency, 0) + order["paid_minor"]
        for order in verified:
            currency = order["currency"]
            bucket, active = (gross, eligible) if order["strict_capture_verified"] else (legacy, legacy_eligible)
            bucket[currency] = bucket.get(currency, 0) + order["paid_minor"]
            if order["current_payment_eligible"]:
                active[currency] = active.get(currency, 0) + order["paid_minor"]
        first_party = advertising_reconciliation = partner_captures = promotion_funnel = None
        if event_store is not None:
            from application.business_flows import ad_spend_guard, projection, promotion_attribution, promotions
            from config.env_flags import env_str
            facts = lambda event_type: projection.flow_rows(event_store, tenant_id=tenant, business_id=business, event_type=event_type, strict=True)  # noqa: E731
            admin_rows, booking_rows = facts("business_admin@v1"), facts("bookings@v1")
            first_party = promotions.first_party_sales_report(admin_rows, booking_rows, tenant_id=tenant, business_id=business)
            partner_captures = promotion_attribution.verified_partner_referral_captures(facts("partners@v1"), booking_rows, leads=leads, orders=orders, tenant_id=tenant, business_id=business)
            promotion_funnel = promotion_attribution.verified_promotion_funnel(booking_rows, history, orders, now_ms=now_ms, origin_reader=getattr(context_reader,"inquiry_origin",None), event_store=event_store, proof_available=checkout is not None, scope={"tenant_id":tenant,"business_id":business})
            try:
                budget = ad_spend_guard.budget_view(event_store, tenant, business)
                advertising_reconciliation = promotion_attribution.advertising_result_reconciliation(admin_rows, booking_rows, budget["provider_costs"], tenant_id=tenant, business_id=business, base_url=env_str("PUBLIC_BASE_URL", ""))
            except (TypeError, ValueError, KeyError, RuntimeError, OSError):
                advertising_reconciliation = None
            require_current_owner(principal, tenant, business)
        diagnosis = mature_funnel_loss(history, orders, now_ms=now_ms, proof_available=checkout is not None, scope={"tenant_id":tenant,"business_id":business})
        advisory, growth_work = None, None
        if event_store is not None and principal.actor_id == principal.subject and principal.metadata.get("principal_kind") == "user":
            from application.organization.projector import durable_experiment_owner
            from contracts.action_budget import mature_growth_review_key
            from core.growth.strategy.plan_manifest import saved_growth_advisory
            from core.growth.strategy.service import mature_qualification_hypothesis

            if durable_experiment_owner(event_store, tenant, business, principal.actor_id):
                from application.lead.projector import LeadProjector
                hint = mature_qualification_hypothesis(diagnosis)
                current_review = None
                if hint:
                    goal = {"mature_qualification_fingerprint":diagnosis["qualification_fingerprint"], "constraints":[hint.action_hints["review_key"]]}
                    saved = saved_growth_advisory(event_store, tenant, business, goal, hint)
                    advisory = {"actor_id":principal.actor_id, "goal":goal, "action_id":mature_growth_review_key(goal), "hypothesis":asdict(hint),
                                "saved_hypothesis_ids":[h.hypothesis_id for h in saved[0][0].top_hypotheses] if saved else []}
                    current_review=(goal["mature_qualification_fingerprint"],hint.action_hints["review_lead_ids"])
                growth_work = LeadProjector(event_store).growth_review_history(tenant_id=tenant,business_id=business,actor=principal.actor_id,commercial_history=history,orders=orders,now_ms=now_ms,review_scope=current_review,history_page=growth_history_page,capture_fact=growth_capture_fact,capture_page=growth_capture_page)
                require_current_owner(principal, tenant, business)
        if growth_history_revision is not None and (not growth_work or growth_work["history_page"]["revision"]!=growth_history_revision or (growth_history_page and growth_history_page*50>=growth_work["history_page"]["total"])):
            raise HTTPException(409,"growth_history_changed")
        if growth_capture_fact and (not growth_work or not growth_work["capture_page"]):
            raise HTTPException(409,"growth_capture_changed")
        return {
            "first_party_attribution": first_party,
            "verified_partner_referral_captures": partner_captures, "verified_promotion_funnel": promotion_funnel,
            "advertising_reconciliation": advertising_reconciliation,
            "provider_capture_attribution": "unassigned_without_verified_offering_and_source_binding",
            "profit_minor": None, "roas": None,
            "tenant_id": tenant,
            "business_id": business,
            "lead_count": sum(statuses.values()),
            "stages": statuses, "observed_at_ms": now_ms, "loss_stage_review": losses,
            "buyer_qualification": qualification_history(purchases, checkout, paid_access, tenant, business, now_ms=now_ms, leads=leads, orders=orders, calibration_history=(history, known_births)),
            "mature_funnel_loss": diagnosis, "mature_qualification_advisory": advisory, "mature_growth_work": growth_work,
            "overdue_lead_review": lead_reviews, "overdue_lead_review_limited": len(priority) > len(lead_reviews),
            "overdue_review_page": {"page": overdue_page, "total": len(priority), "revision": revision},
            "overdue_followup_by_stage": due, "priority_review_stages": sorted(k for k, v in due.items() if v == max(due.values())),
            "current_eligible_minor_by_currency": eligible, "current_legacy_eligible_minor_by_currency": legacy_eligible,
            "order_review_by_blocker": review,
            "order_count": len(orders),
            "externally_verified_order_count": sum(row["strict_capture_verified"] for row in verified),
            "legacy_payment_provenance_unknown_order_count": sum(not row["strict_capture_verified"] for row in verified),
            "legacy_payment_provenance_unknown_minor_by_currency": legacy,
            "verified_gross_captured_minor_by_currency": gross,
            "currently_eligible_order_count": sum(order["current_payment_eligible"] for order in orders),
            "net_revenue_not_computed": True,
            "verified_gross_includes_historical_captures": True,
            "verified_refunded_minor_by_currency": None,
            "verified_net_minor_by_currency": None,
            "refund_scope_status": "complete_multi_order_refund_window_unavailable",
            "external_payment_proof_required": True,
        }

    @router.get("/business-workspace/commercial/qualification-experiments", tags=["business-workspace"])
    async def qualification_experiments(request: Request):
        from application.organization.projector import durable_experiment_owner
        from core.experiments.projections.experiment_status_projection import ExperimentStatusProjection
        from core.experiments.repositories.event_store_repository import (
            EventStoreAssignmentRepository,
            EventStoreExperimentRepository,
            EventStoreResultRepository,
            plan_fingerprint,
        )

        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane")
        actor = str(principal.actor_id or principal.subject or "")
        if not durable_experiment_owner(event_store, tenant, business, actor):
            raise HTTPException(403, "experiment_draft_owner_required")
        scope_args = {"tenant_id": tenant, "business_id": business}
        plans = [(p, receipt) for p, receipt in EventStoreExperimentRepository(event_store, **scope_args).list_with_discard_receipts()
                 if p.subject_key == "lead" and p.metadata.get("historical_cohort_fingerprint")
                 and p.metrics and p.metrics[0].metric_key == "canonical_lead_verified_capture_30d"]
        assignments, results = EventStoreAssignmentRepository(event_store, **scope_args), EventStoreResultRepository(event_store, **scope_args)
        current = {p["payload"]["experiment_id"] for p in qualification_history(purchases, checkout, paid_access, tenant, business)["experiment_proposals"]} if plans else set()
        items = [{**asdict(ExperimentStatusProjection().project(plan, assignments.list_by_experiment(plan.experiment_id), results.list_by_experiment(plan.experiment_id))),
                  "name": plan.name, "hypothesis": plan.hypothesis, "subject_key": plan.subject_key,
                  "audience_key": plan.audience_key, "historical_cohort_fingerprint": plan.metadata["historical_cohort_fingerprint"],
                  "plan_fingerprint": plan_fingerprint(plan), "current_cohort": plan.experiment_id in current,
                  "sample_basis": plan.metadata.get("sample_basis"), "variants": [asdict(v) for v in plan.variants],
                  "metrics": [asdict(m) for m in plan.metrics], "overlap_keys": plan.overlap_keys,
                  "minimum_sample_size": plan.minimum_sample_size, "duration_days": plan.duration_days,
                  "owned_by_session": plan.owner == actor, "discard_receipt": {k:v for k,v in receipt.items() if k != "actor_id"} if receipt else None} for plan, receipt in plans]
        return {"tenant_id": tenant, "business_id": business, "experiments": items}

    @router.post("/business-workspace/commercial/leads/{lead_id}/engagement-review", tags=["business-workspace"])
    async def review_sales_engagement(lead_id: str, request: Request):
        """Read-only safe follow-up/handoff review; never send or persist approvals."""
        tenant, business = scope(request, current_owner=True)
        if context_reader is None:
            raise HTTPException(status_code=503, detail="commercial_context_owner_not_configured")
        body = await json_body(request)
        fields = {
            "expected_fingerprint", "model_confidence", "human_requested",
            "sensitive_context", "pricing_exception", "negative_sentiment",
            "failed_attempts", "customer_opted_out",
        }
        if not set(body) <= fields or not {
            "expected_fingerprint", "model_confidence",
        } <= set(body):
            raise HTTPException(status_code=422, detail="commercial_engagement_fields_invalid")
        try:
            result = context_reader.evaluate_sales_engagement(
                tenant_id=tenant, business_id=business, lead_id=lead_id,
                **body,
            )
            scope(request, current_owner=True)
            return result
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="commercial_lead_not_found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="commercial_engagement_input_invalid") from exc
        except RuntimeError as exc:
            if str(exc).startswith("commercial_context_"):
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise

    def lead_read(lead_id, request, *, advisory=False):
        tenant, business = scope(request, current_owner=True)
        if context_reader is None:
            raise HTTPException(status_code=503, detail="commercial_context_owner_not_configured")
        with _commercial_scope_errors("commercial_lead_not_found"):
            handler = context_reader.read_funnel_advisory if advisory else context_reader.read
            result = handler(tenant_id=tenant, business_id=business, lead_id=lead_id)
            scope(request, current_owner=True)
            return result if advisory else asdict(result)

    @router.get("/business-workspace/commercial/leads/{lead_id}/context", tags=["business-workspace"])
    async def read_commercial_context(lead_id: str, request: Request):
        return lead_read(lead_id, request)

    @router.get("/business-workspace/commercial/leads/{lead_id}/funnel-advisory", tags=["business-workspace"])
    async def read_commercial_funnel_advisory(lead_id: str, request: Request):
        return lead_read(lead_id, request, advisory=True)

    @router.get("/business-workspace/commercial/offers/{program_id}", tags=["business-workspace"])
    async def offers(program_id: str, request: Request):
        tenant, business = scope(request)
        try:
            program = purchases.programs.get(tenant_id=tenant, business_id=business, program_id=program_id)
            if program["status"] != "active":
                raise ValueError("commercial_program_not_published")
            from core.offers.offer_catalog_resolver import OfferCatalogKey
            catalog = purchases.offers.resolve(key=OfferCatalogKey(
                tenant_id=tenant, business_id=business, product_id=program_id,
            ))
            result = []
            for item in catalog.list_offers():
                for currency in ("RUB", "XTR"):
                    try:
                        proof = purchases.priced_offer(
                            tenant_id=tenant, business_id=business, program_id=program_id,
                            offer_id=item.offer_id, currency=currency,
                        )
                    except ValueError:
                        continue
                    result.append(asdict(proof))
            return {"program_id": program_id, "offers": result}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="commercial_program_or_offer_not_found") from exc

    @router.post("/business-workspace/commercial/orders", tags=["business-workspace"])
    async def create_order(request: Request):
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        body = await json_body(request)
        offering = "offering_id" in body
        required = {"lead_id", "customer_id", "idempotency_key", *( ("offering_id", "offer_fingerprint") if offering else ("program_id", "offer_id") )}
        if (not required <= set(body) or set(body) - required - {"currency", "offer_fingerprint"}
                or not all(isinstance(x, str) for x in body.values())
                or body.get("currency", "RUB") not in {"RUB", "XTR"}):
            raise HTTPException(status_code=422, detail="commercial_order_fields_invalid")
        scope(request, current_owner="offer_fingerprint" in body, order_bound=True)
        if "offer_fingerprint" in body and event_store is None:
            require_current_owner(principal, tenant, business)
        with _commercial_scope_errors("commercial_order_party_not_found", conflict=True):
            guard = {"scope_check":lambda: scope(request, current_owner=True, order_bound=True)} if "offer_fingerprint" in body else {}
            return asdict(purchases.prepare_purchase(tenant_id=tenant, business_id=business, **body, **guard))

    @router.get("/business-workspace/commercial/orders", tags=["business-workspace"])
    async def list_orders(request: Request):
        tenant, business = scope(request, order_bound=True)
        return {"orders": _commercial_order_rows(purchases, tenant, business, checkout=checkout, paid_access=paid_access)}

    @router.get("/business-workspace/commercial/reconciliation", tags=["business-workspace"])
    async def commercial_reconciliation(request: Request):
        """P3-49: business invoices vs PSP-confirmed facts through the canonical billing reconciler."""
        from billing.reconciliation_service import BillingReconciliationService

        if not env_bool("BAI_COMMERCIAL_RECONCILIATION_ENABLED", False):  # default OFF
            raise HTTPException(status_code=404, detail="commercial_reconciliation_disabled")
        tenant, business = scope(request, order_bound=True)
        invoices, verified, incomplete = [], [], []
        for row in _commercial_order_rows(purchases, tenant, business, checkout=checkout, paid_access=paid_access):
            if row["payment_readiness_reason"] == "invoice_recovery_required":
                incomplete.append(row["order_id"])
                if row["invoice_status"] == "not_created":
                    continue
            invoices.append(purchases.invoices.get(tenant_id=tenant, business_id=business, invoice_id=row["invoice_id"]))
            if row["provider_verified"]:
                verified.append(row["invoice_id"])
        report = BillingReconciliationService().reconcile_commercial(
            tenant_id=tenant, business_id=business, invoices=invoices, psp_verified_invoice_ids=verified)
        return {"tenant_id": tenant, "business_id": business, "clean": report.is_clean and not incomplete, "incomplete_order_ids": incomplete, "invoices_checked": len(invoices),
                "psp_verified": len(verified), "ledger_source": "billing.invoice_registry",
                "drifts": [{"drift_key": d.drift_key, "expected_minor": d.expected_minor, "observed_minor": d.observed_minor,
                            "delta_minor": d.delta_minor, "severity": d.severity, "invoice_id": d.details.get("invoice_id"),
                            "currency": d.details.get("currency"), "currencies": d.details.get("currencies", [])}
                           for d in report.drifts]}

    @router.post("/business-workspace/commercial/orders/{order_id}/recover-invoice", tags=["business-workspace"])
    async def recover_invoice(order_id: str, request: Request):
        tenant, business = scope(request, current_owner=True, order_bound=True)
        if await json_body(request):
            raise HTTPException(422, "commercial_recovery_accepts_no_claimed_fields")
        with _commercial_scope_errors("commercial_order_not_found", conflict=True):
            purchases.recover_order_invoice(tenant_id=tenant, business_id=business, order_id=order_id,
                scope_check=lambda: scope(request, current_owner=True, order_bound=True))
            return _order_status(purchases, tenant, business, order_id, checkout=checkout, paid_access=paid_access)

    @router.get("/business-workspace/commercial/orders/{order_id}", tags=["business-workspace"])
    async def get_order(order_id: str, request: Request):
        tenant, business = scope(request, order_bound=True)
        with _commercial_scope_errors("commercial_order_not_found"):
            return _order_status(purchases, tenant, business, order_id, checkout=checkout, paid_access=paid_access)

    def order_attribution(tenant, business, order_id):
        return paid_access.outcome_attribution(tenant_id=tenant, business_id=business, order_id=order_id,
            origin_reader=context_reader.inquiry_origin if context_reader is not None else None)

    @router.get("/business-workspace/commercial/orders/{order_id}/attribution", tags=["business-workspace"])
    async def read_order_attribution(order_id: str, request: Request, expense_kind: str | None = Query(None, pattern="^(acquisition|fulfilment|psp_fee|tax|overhead|other)$"), expense_page: int = Query(0, ge=0, le=10000), expense_ids: list[str] | None = Query(None, max_length=60)):
        tenant, business = scope(request, current_owner=True, order_bound=True)
        if paid_access is None or event_store is None:
            raise HTTPException(status_code=503, detail="commercial_attribution_authority_unconfigured")
        with _commercial_scope_errors("commercial_order_not_found"):
            projection = order_attribution(tenant, business, order_id)
            from application.commerce.phase18_commercial_access import historical_cost_binding
            from application.expense import ExpenseProjector
            from application.organization.projector import durable_experiment_owner
            principal,_,_=business_owner_scope(request=request,auth_bundle=auth_bundle)
            actor=principal.actor_id
            if principal.metadata.get("principal_kind")=="user" and actor==principal.subject and durable_experiment_owner(event_store,tenant,business,actor):
                coords=dict(tenant_id=tenant,business_id=business,order_id=order_id)
                anchor=historical_cost_binding(purchases.orders,purchases.invoices,purchases.programs,event_store,**coords)
                payload=projection["payload"]
                payload["owner_cost_statement"]={**ExpenseProjector(event_store).cost_view(**coords,anchor=anchor,eligible=payload["current_payment_eligible"] is True and payload["verified"] is True,expense_kind=expense_kind,expense_page=expense_page,expense_ids=set(expense_ids or ()),now_ms=time.time_ns()//1_000_000),
                    "action":{"tenant_id":tenant,"business_id":business,"actor_id":actor}}
                if not durable_experiment_owner(event_store,tenant,business,actor):
                    raise HTTPException(403,"commercial_cost_owner_required")
        scope(request, current_owner=True, order_bound=True)
        return projection

    @router.post("/business-workspace/commercial/orders/{order_id}/checkout", tags=["business-workspace"])
    async def open_checkout(order_id: str, request: Request):
        tenant, business = scope(request, order_bound=True)
        if checkout is None:
            raise HTTPException(status_code=503, detail="commercial_psp_unconfigured")
        with _commercial_scope_errors("commercial_order_not_found", conflict=True):
            return asdict(checkout.open_checkout(tenant_id=tenant, business_id=business, order_id=order_id))

    @router.post("/business-workspace/commercial/orders/{order_id}/reconcile", tags=["business-workspace"])
    async def reconcile_verified_payment(order_id: str, request: Request):
        tenant, business = scope(request, current_owner=True, order_bound=True)
        if settlement is None:
            raise HTTPException(status_code=503, detail="commercial_settlement_authority_unconfigured")
        body = await json_body(request)
        if body:
            raise HTTPException(status_code=422, detail="commercial_settlement_accepts_no_claimed_payment_fields")
        with _commercial_scope_errors("commercial_order_not_found", conflict=True):
            # The server-held verifier fetches authoritative PSP evidence;
            # client-supplied status, money or evidence can never create revenue.
            receipt = settlement.reconcile(
                tenant_id=tenant, business_id=business, order_id=order_id, scope_check=lambda: scope(request, current_owner=True, order_bound=True),
            )
            response = asdict(receipt)
            if paid_access is not None and event_store is not None:
                response["outcome_attribution"] = order_attribution(tenant, business, order_id)
            if receipt.provider_verified and receipt.evidence_id:
                from attribution.catalog import AttributionEngine

                _, link = purchases._read(tenant_id=tenant, business_id=business, order_id=order_id)
                # A verified PSP capture establishes financial truth, not causal credit.
                # No decision, action or interaction is inferred from a shared customer.
                response["attribution"] = AttributionEngine().attribute_canonical({
                    "tenant_id": tenant, "business_id": business,
                    "customer_id": link["customer_id"], "conversion_id": order_id,
                    "payment_id": receipt.evidence_id,
                    "verified": receipt.billing_status == "paid" and receipt.provider_status == "succeeded",
                    "evidence_refs": (receipt.evidence_id,),
                })
            scope(request, current_owner=True, order_bound=True)
            return response


def _order_status(purchases, tenant, business, order_id, *, checkout=None, paid_access=None):
    order, link = purchases._read(tenant_id=tenant, business_id=business, order_id=order_id)
    invoice, summary = commercial_invoice_snapshot(purchases.invoices, order, link)
    opened, verified, current_eligible, readiness_reason, observed_at_ms = commercial_payment_projection(
        invoices=purchases.invoices, checkouts=checkout, paid_access=paid_access, order=order, invoice=invoice)
    saved = checkout._saved(tenant_id=tenant, business_id=business, order_id=order_id) if verified and checkout is not None else None
    strict_proof = purchases.invoices.verified_commercial_payment_proof(
        tenant_id=tenant, business_id=business, invoice_id=summary["invoice_id"],
        provider_name=saved.provider_name, external_reference=saved.external_reference, require_live_merchant=True, include_known_at=True) if saved else None
    strict_capture = strict_proof is not None
    story = {}
    if env_bool("BAI_ORDER_PAYMENT_STORY_ENABLED", False):
        story = {"story": _order_story(order_status=order.lifecycle_status.value, invoice_status=summary["invoice_status"],
                                       amount_minor=summary["amount_minor"], paid_minor=summary["paid_minor"],
                                       checkout_opened=opened, provider_verified=strict_capture,
                                       current_eligible=current_eligible, readiness_reason="legacy_mode_unknown" if verified and not strict_capture else readiness_reason)}
    return {
        **story,
        "order_id": order_id, "status": order.lifecycle_status.value, "order_created_at_ms": order.created_at_ms,
        **summary, "offer_id": link["offer_id"], "offer_fingerprint": link["offer_fingerprint"],
        "lead_id": link["lead_id"], "customer_id": link["customer_id"],
        "program_id": link.get("program_id"),
        **({"offering_id": link["offering_id"], "offering_title": link["offering_title"], "checkout_supported": False, "fulfilment_supported": False}
           if order.order_kind == OFFERING_ORDER_KIND else {}),
        "provider_verified": verified, "strict_capture_verified": strict_capture, "payment_proof_observed_at_ms": observed_at_ms,
        "payment_proof_known_at_ms": strict_proof[2] if strict_proof and len(strict_proof) == 3 else None,
        "current_payment_eligible": current_eligible,
        "payment_readiness_reason": readiness_reason,
    }

def _order_story(*, order_status: str, invoice_status: str, amount_minor: int, paid_minor: int,
                 checkout_opened: bool, provider_verified: bool,
                 current_eligible: bool = False, readiness_reason: str = "") -> dict:
    """Read-only canonical order+invoice+PSP history; unverified paid invoices are not revenue."""
    issued = invoice_status in {"issued", "partially_paid", "paid", "void", "credited", "uncollectible"}
    steps = [
        ("inquiry", True), ("order_created", True), ("invoice_issued", issued),
        ("checkout_opened", bool(checkout_opened)), ("payment_received", paid_minor > 0),
        ("paid_in_full", invoice_status == "paid" and paid_minor == amount_minor),
        ("provider_verified", bool(provider_verified)),
    ]
    verified_full = bool(provider_verified) and invoice_status == "paid" and amount_minor > 0 and paid_minor == amount_minor
    if readiness_reason == "legacy_mode_unknown":
        state = "legacy_provenance_unknown"
    elif invoice_status in {"void", "credited", "uncollectible"} or order_status not in {"active", "fulfilled"}:
        state = "closed_without_revenue" if not provider_verified else "reversed"
    elif verified_full and readiness_reason == "payment_reversed_or_disputed":
        state = "reversed"
    elif verified_full:
        state = ("revenue_confirmed" if current_eligible else
                 "reversed" if readiness_reason == "payment_reversed_or_disputed" else "needs_reconciliation")
    elif invoice_status == "paid":
        state = "needs_reconciliation"
    elif paid_minor > 0:
        state = "partially_paid"
    elif checkout_opened:
        state = "awaiting_payment"
    else:
        state = "awaiting_checkout" if issued else "draft"
    return {"state": state, "steps": [{"step": name, "done": done} for name, done in steps],
            "counts_as_revenue": bool(provider_verified) and state == "revenue_confirmed",
            "ledger_source": "billing.invoice_registry"}


__all__ = ["register_business_workspace_commercial_routes", "CANON_PHASE18_COMMERCIAL_OWNER_API"]
