"""Authenticated explicit-command binding for the public execute-action API.

This is not a recommendation engine and not a second DecisionCore.  The API
security perimeter has already authenticated and authorized one explicit human
or service command.  This boundary only binds that command to immutable
identity coordinates and signs the canonical DecisionCommand envelope.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from application.decisioning.decision_command import DecisionCommand
from contracts.action_budget import (
    CRM_OWNER_WORK_FIELDS,
    allowed_ad_funding_command,
    allowed_experiment_command,
    allowed_growth_advisory_command,
    allowed_owner_booking_command,
    allowed_owner_cost_command,
    allowed_owner_publication_command,
    crm_owner_work_coordinates,
    market_growth_review_key,
    mature_growth_review_key,
    owner_cost_coordinates,
    owner_growth_review_key,
    owner_publication_coordinates,
    program_completion_coordinates,
    qualification_draft_requested,
    sales_ai_source_coordinates,
)
from core.users.read_model import USER_TIMEZONE_SETTING_KEY
from kernel.decisioning.route_contract import EXPECTED_ISSUER_ID, DecisionRouteViolation
from kernel.world_state import WorldStateV1

if TYPE_CHECKING:
    from entrypoints.api.request_context import RequestContext

CANON_AUTHENTICATED_DECISION_COMMAND_BINDING = True
CANON_AUTHENTICATED_COMMAND_NO_SELECTION = True
CANON_AUTHENTICATED_COMMAND_NO_EXECUTION = True


def _system_clock_ms() -> int:
    return int(time.time() * 1000)


def _stable_state_hash(*, action: str, payload: Mapping[str, Any], context: RequestContext) -> str:
    body = {
        "action": str(action),
        "payload": dict(payload),
        "tenant_id": context.validated_tenant_id(required=True),
        "actor_id": str(context.actor_id or ""),
        "subject": str(context.subject or ""),
        "correlation_id": context.normalized_correlation_id(),
    }
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuthenticatedDecisionCommandBinding:
    keyring: Any
    clock_ms: Callable[[], int] = _system_clock_ms
    ttl_ms: int = 5 * 60 * 1000
    world_state_provider: Callable[[RequestContext, Mapping[str, Any]], WorldStateV1] | None = None
    snapshot_store: Any | None = None

    def _bind_snapshot(self, *, context: RequestContext, payload: Mapping[str, Any]) -> tuple[str, str] | None:
        if self.world_state_provider is None and self.snapshot_store is None:
            return None  # Legacy command binding is not execution evidence.
        if self.world_state_provider is None or self.snapshot_store is None:
            raise DecisionRouteViolation("authenticated world owner incomplete")
        world = self.world_state_provider(context, payload)
        if not isinstance(world, WorldStateV1):
            raise DecisionRouteViolation("canonical authenticated world state required")
        business = str(payload.get("business_id") or "")
        if (world.tenant_id != payload["tenant_id"] or world.user_id != payload["actor_id"]
                or str(world.meta.get("business_id") or "") != business):
            raise DecisionRouteViolation("authenticated world scope mismatch")
        if not 0 <= int(self.clock_ms()) - world.timestamp_ms <= self.ttl_ms:
            raise DecisionRouteViolation("authenticated world state stale")
        raw = world.canonical_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        snapshot_id = f"api-world-{digest}"
        self.snapshot_store.put(snapshot_id, raw)
        if self.snapshot_store.get(snapshot_id) != raw:
            raise DecisionRouteViolation("authenticated world snapshot readback failed")
        return snapshot_id, digest

    def signed_envelope(
        self,
        *,
        action: str,
        payload: Mapping[str, Any],
        request_context: RequestContext,
        action_id: str,
    ) -> Any:
        if request_context.metadata.get("authenticated_principal") is not True:
            raise DecisionRouteViolation("authenticated principal proof is required")
        tenant_id = request_context.validated_tenant_id(required=True)
        actor_id = str(request_context.actor_id or request_context.subject or "").strip()
        if not actor_id:
            raise DecisionRouteViolation("authenticated actor_id is required")
        normalized_action = str(action or "").strip()
        normalized_action_id = str(action_id or "").strip()
        if not normalized_action:
            raise DecisionRouteViolation("action is required")
        if not normalized_action_id:
            raise DecisionRouteViolation("action_id is required")

        issued_at_ms = int(self.clock_ms())
        correlation_id = request_context.normalized_correlation_id()
        request_id = request_context.normalized_request_id()
        command_payload = dict(payload)
        # API proof is carried inside the already-reserved schema metadata
        # rather than adding arbitrary top-level keys to every action schema.
        # Neither the caller's claimed actor nor its governance roles are authority.
        for key in ("subject", "request_id", "correlation_id", "command_source", "role_ids", "run_id"):
            command_payload.pop(key, None)
        supplied_meta = command_payload.get("meta")
        meta = {"source": supplied_meta["source"]} if isinstance(supplied_meta, Mapping) and isinstance(supplied_meta.get("source"), str) else {}
        meta.update({
            "actor_id": actor_id,
            "role_ids": sorted(set(str(role) for role in request_context.metadata.get("principal_roles", ()))),
            "authenticated_command": {
                "source": "authenticated_api",
                "subject": str(request_context.subject or ""),
                "request_id": request_id,
                "correlation_id": correlation_id,
            },
        })
        if action == "sales_pipeline@v1" and command_payload.get("op") in ("crm_next", "crm_ai_draft", *CRM_OWNER_WORK_FIELDS) or owner_publication_coordinates(action,command_payload) or owner_cost_coordinates(action,command_payload) or mature_growth_review_key(command_payload.get("goal")):
            meta["authenticated_command"]["principal_kind"] = request_context.metadata.get("authenticated_principal_kind")
        business = str(request_context.metadata.get("authenticated_business_id") or "").strip()
        if business:
            if command_payload.get("business_id") not in (None, "", business):
                raise DecisionRouteViolation("authenticated business scope mismatch")
            command_payload["business_id"] = business
            meta["authenticated_command"]["business_id"] = business
        command_payload.update({"tenant_id": tenant_id, "actor_id": actor_id,
                                "action_id": normalized_action_id, "meta": meta})
        snapshot = self._bind_snapshot(context=request_context, payload=command_payload)
        issued_at_ms = int(self.clock_ms())
        snapshot_id, state_hash = snapshot or (request_id, _stable_state_hash(
            action=normalized_action, payload=command_payload, context=request_context))
        command = DecisionCommand(
            decision_id=f"api-command:{tenant_id}:{normalized_action_id}",
            correlation_id=correlation_id,
            issuer_id=EXPECTED_ISSUER_ID,
            action=normalized_action,
            payload=command_payload,
            snapshot_id=snapshot_id,
            state_hash=state_hash,
            policy_id="authenticated-api-command@v1",
            issued_at_ms=issued_at_ms,
            expires_at_ms=issued_at_ms + max(1, int(self.ttl_ms)),
        )
        return command.to_signed_envelope(self.keyring)


def authorize_authenticated_self_setting(decision: Any) -> bool:
    """Initial API authority for the existing user's own timezone preference.
    No generic admin or provider actions are admitted by this capability."""
    body = decision.payload
    if (decision.policy_id != "authenticated-api-command@v1" or decision.action != "set_user_setting@v1"
            or body.get("key") != USER_TIMEZONE_SETTING_KEY or body.get("user_id") != body.get("actor_id")
            or set(body) - {"tenant_id", "business_id", "actor_id", "user_id", "key", "value", "action_id", "idempotency_key", "meta"}):
        return False
    meta = body.get("meta") or {}
    command = meta.get("authenticated_command") or {}
    if (meta.get("actor_id") != body.get("actor_id") or command.get("source") != "authenticated_api"
            or body.get("business_id") not in (None, "", command.get("business_id"))):
        return False
    try:
        ZoneInfo(body["value"])
    except (ZoneInfoNotFoundError, TypeError, ValueError, KeyError):
        return False
    return True


def durable_experiment_owner(store, tenant, business, actor):
    from application.organization.registry import active_businesses
    from core.admin.roles_read_model import role_bindings

    if not (store and tenant and business and actor and business in active_businesses(store, tenant_id=tenant)):
        return False
    grants = role_bindings(store, tenant_id=tenant, user_id=actor)
    return "owner" in grants.get(business, set()) | grants.get("", set())


def authorize_authenticated_command(decision, *, event_store=None):
    if authorize_authenticated_self_setting(decision):
        return True
    body = decision.payload
    meta = body.get("meta") or {}
    proof = meta.get("authenticated_command") or {}
    actor, business = body.get("actor_id"), body.get("business_id")
    return (decision.policy_id == "authenticated-api-command@v1"
            and (allowed_experiment_command(decision.action, body) or allowed_growth_advisory_command(decision.action, body) or allowed_ad_funding_command(decision.action, body) or allowed_owner_booking_command(decision.action,body) or allowed_owner_publication_command(decision.action,body) or allowed_owner_cost_command(decision.action,body) or crm_owner_work_coordinates(decision.action, body) is not None or sales_ai_source_coordinates(decision.action, body) is not None or (program_completion_coordinates(decision.action, body) is not None and body.get("user_id") == actor))
            and actor == meta.get("actor_id") == proof.get("subject") and proof.get("source") == "authenticated_api"
            and business == proof.get("business_id") and "owner" in meta.get("role_ids", [])
            and durable_experiment_owner(event_store, body.get("tenant_id"), business, actor))


def current_growth_advisory_hint(store, tenant, business, goal):
    from core.growth.strategy.service import market_funnel_hypothesis
    from storage.evidence_wiring import build_canonical_evidence_store

    if mature_growth_review_key(goal):
        from core.growth.strategy.service import current_mature_qualification_hint
        hint = current_mature_qualification_hint(store, tenant, business)
        return hint if hint and isinstance(goal, dict) and goal.get("constraints") == [hint.action_hints["review_key"]] else None
    if not market_growth_review_key(goal):
        return None
    record = build_canonical_evidence_store().get(tenant_id=tenant, evidence_id=goal["market_evidence_id"])
    selection = {key: goal[key] for key in ("market_opportunity_id", "market_review_revision")}
    hint = market_funnel_hypothesis(store, record, tenant_id=tenant, business_id=business, selection=selection)
    return hint if hint and goal["constraints"] == [hint.action_hints["review_key"]] else None


def sealed_growth_advisory(store, tenant, business, goal):
    from core.growth.strategy.backlog_store import load_generated_plan_for_decision
    from core.growth.strategy.plan_manifest import load_plan_manifest
    key = owner_growth_review_key(goal)
    if not key:
        return None
    scope = dict(tenant_id=tenant, business_id=business, decision_id=f"api-command:{tenant}:{key}")
    manifest, completed = load_plan_manifest(store, **scope), load_generated_plan_for_decision(store, **scope)
    if (manifest and completed and len(manifest[0].top_hypotheses) == 1
            and json.dumps(asdict(manifest[0]), sort_keys=True) == json.dumps(asdict(completed[0]), sort_keys=True)
            and tuple(goal["constraints"]) == manifest[0].goal.constraints):
        return manifest, completed
    return None


def saved_growth_advisory(store, tenant, business, goal, hint):
    saved = sealed_growth_advisory(store, tenant, business, goal) if hint and goal["constraints"] == [hint.action_hints["review_key"]] else None
    if saved is not None:
        hints = saved[0][0].top_hypotheses[0].action_hints
        if {k:v for k,v in hints.items() if k != "window_end_ms"} == {k:v for k,v in hint.action_hints.items() if k != "window_end_ms"}:
            return saved
    return None


def mature_work_binding(store, tenant, business, actor, fingerprint, lead_id):
    from core.events.log import EventLog
    from core.growth.strategy.event_types import GROWTH_STRATEGY_GENERATED, GROWTH_STRATEGY_PLAN_MANIFEST
    if not isinstance(fingerprint, str):
        return None
    goal = {"mature_qualification_fingerprint":fingerprint,"constraints":["mature-qualification:"+fingerprint]}
    saved = sealed_growth_advisory(store, tenant, business, goal)
    if saved is None:
        return None
    manifest, completed = saved
    plan, hint = manifest[0], manifest[0].top_hypotheses[0]
    if (hint.metric != "canonical_mature_lead_qualification_30d" or "mature_qualification_evidence_only" not in plan.notes
            or hint.action_hints.get("mature_qualification_fingerprint") != fingerprint or lead_id not in hint.action_hints.get("review_lead_ids", [])
            or hint.action_hints.get("external_writes") is not False or hint.action_hints.get("budget_minor") != 0):
        return None
    decision, log = f"api-command:{tenant}:{owner_growth_review_key(goal)}", EventLog(store,tenant=tenant)
    if not all(any(e.get("event_id")==ref and e.get("user_id")==actor and e.get("source")=="growth_strategy" for e in log.get_events(decision,kind))
               for kind,ref in ((GROWTH_STRATEGY_PLAN_MANIFEST,manifest[1]),(GROWTH_STRATEGY_GENERATED,completed[1]))):
        return None
    return {"growth_review":fingerprint,"hypothesis_id":hint.hypothesis_id,"generation_event_id":completed[1],"plan_created_ms":plan.created_ms}


def verify_growth_advisory(store, tenant, business, actor, body, details):
    from core.events.log import EventLog
    from core.growth.strategy.event_types import GROWTH_STRATEGY_GENERATED, GROWTH_STRATEGY_PLAN_MANIFEST
    goal, decision = body.get("goal"), details.get("decision_id")
    key = owner_growth_review_key(goal)
    if not durable_experiment_owner(store, tenant, business, actor) or not key or decision != f"api-command:{tenant}:{key}":
        return False
    saved = saved_growth_advisory(store, tenant, business, goal, current_growth_advisory_hint(store,tenant,business,goal))
    if saved is None:
        return False
    manifest, completed = saved
    log = EventLog(store, tenant=tenant)
    return ((details.get("verification") or {}).get("external_refs") == [completed[1]]
            and all(any(event.get("event_id") == event_id and event.get("user_id") == actor and event.get("correlation_id") == details.get("correlation_id")
                        for event in log.get_events(decision, kind)) for kind, event_id in ((GROWTH_STRATEGY_GENERATED, completed[1]), (GROWTH_STRATEGY_PLAN_MANIFEST, manifest[1]))))


def verify_crm_next(store, tenant, business, actor, body, details):
    from application.lead.projector import LeadProjector
    if ai := sales_ai_source_coordinates("sales_pipeline@v1", body):
        from application.business_flows.sales_ai import current_source_draft
        current = current_source_draft(store, tenant, business, ai) if durable_experiment_owner(store, tenant, business, actor) else None
        return bool(current and current.get("ai_draft_reply") and details.get("sales_ai_receipt") == current.get("ai_review_token") and details.get("customer_message_sent") is False)
    coordinates = crm_owner_work_coordinates("sales_pipeline@v1", body)
    if coordinates is None or not durable_experiment_owner(store, tenant, business, actor):
        return False
    try:
        projector = LeadProjector(store)
        scope = dict(tenant_id=tenant, business_id=business, lead_id=coordinates["lead_id"])
        lead = projector.get(**scope)
        op = body["op"]
        if op == "crm_note":
            from application.lead.registry import owner_note_text
            note = owner_note_text(coordinates["note"])
            matched = bool(note and projector.notes(**scope, limit=1) == [{"text":note, "at_ms":lead.updated_at_ms, "by":actor}])
        elif op in ("crm_take", "crm_assign"):
            from application.lead.registry import crm_assignable_members
            assignee = actor if op == "crm_take" else coordinates["assignee"] or None
            matched = lead.assignee == assignee and (not assignee or assignee in crm_assignable_members(store, tenant, business))
        elif op == "crm_stage":
            matched = lead.status == coordinates["stage"]
        else:
            from application.lead.registry import parse_lead_work
            from application.organization.registry import business_timezone

            _, change = parse_lead_work(op, body["arg"], actor=actor, members=set(), tz=business_timezone(store, tenant_id=tenant, business_id=business))
            matched = (lead.next_contact_at_ms, lead.next_contact_action) == (change.get("next_contact_at_ms"), change.get("next_contact_action"))
        if fp := coordinates.get("growth_review"):
            binding = mature_work_binding(store, tenant, business, actor, fp, lead.lead_id)
            matched = matched and binding is not None and any(row["decision_id"] == details.get("decision_id") and row["actor_id"] == actor and row["provenance"] == binding
                and row["event_time_ms"] == lead.updated_at_ms and row["evidence_ids"] == (binding["generation_event_id"],) for row in projector._facts(**scope))
        matched = matched and lead.updated_at_ms > coordinates.get("expected_updated_at_ms", -1)
        return matched and details.get("lead") == {
            "lead_id":lead.lead_id, "sales_stage":lead.status, "assignee":lead.assignee,
            "next_contact_at_ms":lead.next_contact_at_ms, "next_contact_action":lead.next_contact_action, "updated_at_ms":lead.updated_at_ms}
    except (LookupError, ValueError, OverflowError, RuntimeError):
        return False

def verify_owner_cost_statement(store,tenant,business,actor,body,details):
    from application.expense import ExpenseProjector, cost_digest
    from runtime.executor_api_support import read_historical_order_cost_binding
    req=owner_cost_coordinates("business_admin@v1",body)
    if req is None or not durable_experiment_owner(store,tenant,business,actor): return False
    try:
        scope=dict(tenant_id=tenant,business_id=business,order_id=req["order_id"])
        binding=read_historical_order_cost_binding(store,**scope)
        if binding is None or cost_digest(binding)!=req["anchor"]: return False
        return ExpenseProjector(store).verify_cost_statement(binding,req,actor,details)
    except (LookupError,ValueError,TypeError,RuntimeError): return False


def verify_program_completion(store, tenant, business, actor, body, details):
    from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry

    coordinates = program_completion_coordinates("business_admin@v1", body)
    if coordinates is None or not durable_experiment_owner(store, tenant, business, actor):
        return False
    try:
        position = coordinates.pop("lesson_position")
        records = ProgramPublicationRegistry(event_store=store, idempotency_store=None).list_lesson_completions(
            tenant_id=tenant, business_id=business, **coordinates)
        return any(row.get("lesson_position") == position and row.get("status") == "completed"
                   and row == details.get("completion") for row in records)
    except (KeyError, ValueError, RuntimeError):
        return False


def verify_experiment_draft(store, tenant, business, actor, body, details, *, action="create_experiment@v1"):
    from core.experiments.repositories.event_store_repository import EventStoreExperimentRepository, plan_fingerprint

    repository = EventStoreExperimentRepository(store, tenant_id=tenant, business_id=business)
    plan = repository.get(details.get("experiment_id", ""))
    if action == "discard_experiment_draft@v1":
        return (plan is not None and plan.experiment_id == body.get("experiment_id") and plan.owner == actor
                and plan.status.value == details.get("experiment_status") == "discarded"
                and plan_fingerprint(plan) == details.get("plan_fingerprint")
                and repository.discard_receipt(plan.experiment_id) == {"actor_id": actor, "expected_plan_fingerprint": body["expected_plan_fingerprint"],
                    "decision_id": details.get("decision_id"), "correlation_id": details.get("correlation_id")})
    if plan is not None and qualification_draft_requested(body) and (plan.experiment_id != body.get("experiment_id") or plan.subject_key != body.get("subject_key")
                or plan.audience_key != body.get("audience_key") or any(plan.metadata.get(k) != v for k, v in body["metadata"].items())
                or [{"name": v.name, "role": v.role.value, "traffic_share": v.traffic_share} for v in plan.variants] != body["variants"]):
        return False
    return (plan is not None and plan.status.value == details.get("experiment_status") == "draft"
            and plan.metadata.get("decision_id") == details.get("decision_id")
            and plan.metadata.get("correlation_id") == details.get("correlation_id")
            and plan.name == body["name"].strip() and plan.hypothesis == body["hypothesis"].strip()
            and plan.owner == actor and plan_fingerprint(plan) == details.get("plan_fingerprint")
            and plan.metrics[0].metric_key == body["primary_metric"].strip()
            and plan.minimum_sample_size == body.get("minimum_sample_size", 100)
            and plan.duration_days == body.get("duration_days", 14)
            and plan.overlap_keys == [str(key).strip() for key in body.get("overlap_keys", [])])


__all__ = [
    "AuthenticatedDecisionCommandBinding",
    "CANON_AUTHENTICATED_COMMAND_NO_EXECUTION",
    "CANON_AUTHENTICATED_COMMAND_NO_SELECTION",
    "CANON_AUTHENTICATED_DECISION_COMMAND_BINDING",
]
