from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ActionBudget:
    currency: str = ''
    amount: float = 0.0
    daily_cap: float = 0.0


# Closed read-only routes exempted from action-budget consumption.
ADMIN_ANALYTICS_ROUTES = frozenset({
    "admin:segments", "admin:ab", "admin:giftshare", "admin:funnel2", "admin:kpi",
})

EXPERIMENT_DRAFT_ACTIONS = frozenset({"create_experiment@v1", "discard_experiment_draft@v1"})
_DRAFT_SCOPE_FIELDS = frozenset({"tenant_id", "business_id", "actor_id", "action_id", "meta", "idempotency_key"})
EXPERIMENT_DRAFT_FIELDS = _DRAFT_SCOPE_FIELDS | {"draft_only", "name", "hypothesis", "primary_metric", "minimum_sample_size", "duration_days", "overlap_keys"}

# These fields are allowed only as the complete, server-validated qualification proposal.
QUALIFICATION_DRAFT_FIELDS = frozenset({"experiment_id", "subject_key", "audience_key", "variants", "metadata"})


def qualification_draft_requested(payload):
    return bool(QUALIFICATION_DRAFT_FIELDS & set(payload))


def qualification_draft_shape(payload):
    metadata = payload.get("metadata")
    fingerprint = metadata.get("historical_cohort_fingerprint", "") if isinstance(metadata, dict) else ""
    audience = payload.get("audience_key")
    return (set(payload) >= QUALIFICATION_DRAFT_FIELDS and isinstance(fingerprint, str)
            and len(fingerprint) == 64 and all(char in "0123456789abcdef" for char in fingerprint)
            and set(metadata) == {"historical_cohort_fingerprint", "sample_basis"}
            and metadata["sample_basis"] == "operational_floor_not_power_calculation"
            and payload.get("experiment_id") == "exp_" + fingerprint[:32]
            and payload.get("subject_key") == "lead" and isinstance(audience, str) and bool(audience)
            and payload.get("overlap_keys") == ["lead_qualification:" + audience]
            and payload.get("primary_metric") == "canonical_lead_verified_capture_30d"
            and payload.get("duration_days") == 60 and payload.get("minimum_sample_size") == 100
            and payload.get("variants") == [{"name": "Текущий сценарий", "role": "control", "traffic_share": 0.5},
                {"name": "Уточнение потребности", "role": "treatment", "traffic_share": 0.5}])


def allowed_experiment_draft(payload):
    if not qualification_draft_requested(payload):
        return not set(payload) - EXPERIMENT_DRAFT_FIELDS
    return not set(payload) - EXPERIMENT_DRAFT_FIELDS - QUALIFICATION_DRAFT_FIELDS and qualification_draft_shape(payload)

def program_completion_coordinates(action, payload):
    if (action != "business_admin@v1" or payload.get("op") != "program_lesson_complete" or payload.get("channel") != "web"
            or set(payload) - _DRAFT_SCOPE_FIELDS - {"op", "channel", "user_id", "arg"}):
        return None
    try:
        raw = payload["arg"]
        if not isinstance(raw, str) or len(raw) > 1024:
            return None
        data = json.loads(raw)
        if (set(data) == {"program_id", "enrollment_id", "lesson_position"}
                and all(isinstance(data[k], str) and 0 < len(data[k]) <= 200 and data[k] == data[k].strip() for k in ("program_id", "enrollment_id"))
                and type(data["lesson_position"]) is int and 1 <= data["lesson_position"] <= 100):
            return data
    except (ValueError, KeyError, TypeError):
        pass
    return None


def market_growth_review_key(goal):
    if (isinstance(goal, dict) and set(goal) == {"market_evidence_id", "market_opportunity_id", "market_review_revision", "constraints"}
            and all(isinstance(goal[k], str) and 0 < len(goal[k]) <= 256 for k in ("market_evidence_id", "market_opportunity_id", "market_review_revision"))
            and isinstance(goal["constraints"], list) and len(goal["constraints"]) == 1
            and isinstance(goal["constraints"][0], str) and 7 < len(goal["constraints"][0]) <= 1024 and goal["constraints"][0].startswith("market:")):
        return "market-funnel-" + hashlib.sha256(goal["constraints"][0].encode()).hexdigest()
    return None


def mature_growth_review_key(goal):
    fp = goal.get("mature_qualification_fingerprint") if isinstance(goal, dict) else None
    if isinstance(fp, str) and re.fullmatch(r"[0-9a-f]{64}", fp) and set(goal) == {"mature_qualification_fingerprint", "constraints"} and goal["constraints"] == ["mature-qualification:" + fp]:
        return "mature-qualification-" + fp
    return None


def owner_growth_review_key(goal):
    return market_growth_review_key(goal) or mature_growth_review_key(goal)


def allowed_growth_advisory_command(action, payload):
    meta, goal = payload.get("meta") or {}, payload.get("goal")
    proof = meta.get("authenticated_command") if isinstance(meta, dict) else None
    key = owner_growth_review_key(goal)
    return (isinstance(proof, dict) and (not mature_growth_review_key(goal) or proof.get("principal_kind") == "user") and action == "growth_strategy_generate@v1" and payload.get("channel") == "web"
            and not set(payload) - _DRAFT_SCOPE_FIELDS - {"user_id", "channel", "goal"}
            and payload.get("actor_id") == payload.get("user_id") == meta.get("actor_id") == proof.get("subject") and bool(payload.get("user_id"))
            and payload.get("business_id") == proof.get("business_id") and proof.get("source") == "authenticated_api"
            and "owner" in (meta.get("role_ids") or []) and key is not None and payload.get("action_id") == payload.get("idempotency_key") == key)



AD_FUNDING_READBACK_OPS = frozenset({"ad_targets", "ad_balance", "ad_funding_check", "ad_funding_handoff", "ad_funding_assess"})
AD_BUDGET_WRITE_OPS = frozenset({"ad_budget_set", "ad_budget_hold", "ad_budget_release", "ad_budget_sync"})


def direct_target_coordinates(arg):
    if arg == "":
        return ()
    if isinstance(arg,str) and len(arg)<=184:
        parts=arg.split(" | ")
        if len(parts)==2 and 0<len(parts[0])<=160 and parts[0].strip()==parts[0] and "::" not in parts[0] and "|" not in parts[0] and parts[1].isascii() and parts[1].isdecimal() and len(parts[1])<=19 and 0<int(parts[1])<2**63 and str(int(parts[1]))==parts[1]:
            return tuple(parts)
    return None

def allowed_ad_funding_command(action, payload):
    meta = payload.get("meta")
    proof = meta.get("authenticated_command") if isinstance(meta, dict) else None
    arg, op = payload.get("arg"), payload.get("op")
    return (isinstance(proof, dict) and action == "business_admin@v1" and payload.get("channel") == "web"
            and isinstance(op, str) and op in AD_FUNDING_READBACK_OPS | AD_BUDGET_WRITE_OPS and not set(payload) - _DRAFT_SCOPE_FIELDS - {"user_id", "channel", "op", "arg"}
            and (direct_target_coordinates(arg) is not None if op=="ad_targets" else isinstance(arg,str) and 0 < len(arg) <= (160 if op in {"ad_balance", "ad_funding_check"} else 4096))
            and payload.get("actor_id") == payload.get("user_id") == meta.get("actor_id") == proof.get("subject") and bool(payload.get("user_id"))
            and payload.get("business_id") == proof.get("business_id") and proof.get("source") == "authenticated_api"
            and "owner" in (meta.get("role_ids") or []))
OWNER_BOOKING_OPS=frozenset({"add_slot","edit_slot","reschedule_slot","close_slot"})

def owner_request_timezone_matches(coordinates, canonical_timezone):
    return bool(coordinates and canonical_timezone is not None and coordinates.get("timezone") == canonical_timezone)

def owner_booking_coordinates(action,payload):
    op=payload.get("op")
    if action!="bookings@v1" or not isinstance(op,str) or op not in OWNER_BOOKING_OPS or payload.get("channel")!="web" or not isinstance(payload.get("arg"),str) or len(payload["arg"])>2048:
        return None
    try:
        row=json.loads(payload["arg"])
        fields={"timezone"} | ({"offering_id","offering_title","local_start","duration_min"} if op=="add_slot" else {"slot"} | ({"duration_min"} if op=="edit_slot" else {"local_start"} if op=="reschedule_slot" else set()))
        if not isinstance(row,dict) or set(row)!=fields or not isinstance(row["timezone"],str) or not 0<len(row["timezone"])<=100:
            return None
        if op!="add_slot" and (not isinstance(row["slot"],dict) or set(row["slot"])!={"id","title","starts_at_ms","duration_min","status","revision","offering_id","web_editable"} or row["slot"]["status"]!="open" or row["slot"]["web_editable"] is not True or any(type(row["slot"][k]) is not int for k in ("starts_at_ms","duration_min","revision"))):
            return None
        if ("duration_min" in row and (type(row["duration_min"]) is not int or not 5<=row["duration_min"]<=480)) or ("local_start" in row and (not isinstance(row["local_start"],str) or len(row["local_start"])!=16)):
            return None
        return row
    except (ValueError,TypeError,KeyError):
        return None

def _owner_web_identity(payload):
    meta=payload.get("meta") or {}
    proof=meta.get("authenticated_command") if isinstance(meta,dict) else None
    return (isinstance(proof,dict)
        and not set(payload)-_DRAFT_SCOPE_FIELDS-{"user_id","channel","op","arg"}
        and payload.get("actor_id")==payload.get("user_id")==meta.get("actor_id")==proof.get("subject") and bool(payload.get("user_id"))
        and payload.get("business_id")==proof.get("business_id") and proof.get("source")=="authenticated_api" and "owner" in (meta.get("role_ids") or []))


def allowed_owner_booking_command(action,payload):
    return owner_booking_coordinates(action,payload) is not None and _owner_web_identity(payload)

OWNER_PUBLICATION_OPS=frozenset({"post_add","post_schedule","post_unschedule","post_cancel","post_publish","post_retire"})


def owner_publication_coordinates(action,payload):
    op=payload.get("op")
    if action!="business_admin@v1" or not isinstance(op,str) or op not in OWNER_PUBLICATION_OPS or payload.get("channel")!="web" or not isinstance(payload.get("arg"),str) or len(payload["arg"])>25000: return None
    try:
        row=json.loads(payload["arg"])
        fields={"timezone"} | ({"channel","title","body"} if op=="post_add" else {"pub_id","revision"} | ({"local_start"} if op=="post_schedule" else {"confirmed_manual_publication"} if op=="post_publish" else set()))
        if not isinstance(row,dict) or set(row)!=fields or not isinstance(row["timezone"],str) or not 0<len(row["timezone"])<=100: return None
        if op=="post_add":
            if row["channel"] not in {"telegram","vk","max","other"} or not all(isinstance(row[k],str) and 0<len(row[k].strip())<=limit for k,limit in (("title",180),("body",4000))) or "|" in row["title"]: return None
        elif not isinstance(row["pub_id"],str) or not re.fullmatch(r"pub_[a-f0-9]{16}",row["pub_id"]) or type(row["revision"]) is not int or row["revision"]<1: return None
        if op=="post_schedule" and (not isinstance(row["local_start"],str) or len(row["local_start"])!=16) or op=="post_publish" and row.get("confirmed_manual_publication") is not True: return None
        return row
    except (ValueError,TypeError,KeyError): return None

def allowed_owner_publication_command(action,payload):
    return owner_publication_coordinates(action,payload) is not None and _owner_web_identity(payload) and payload["meta"]["authenticated_command"].get("principal_kind")=="user"


ORDER_COST_CATEGORIES = ("acquisition", "fulfilment", "psp_fee", "tax", "overhead", "other")

def valid_order_cost_request(row):
    try:
        def opaque(value): return isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,200}",value) is not None
        if (not isinstance(row,dict) or set(row)!={"order_id","anchor","expected_statement_id","costs","confirmed"} or not opaque(row["order_id"])
                or not isinstance(row["anchor"],str) or not re.fullmatch(r"[a-f0-9]{64}",row["anchor"]) or row["confirmed"] is not True
                or row["expected_statement_id"] is not None and not opaque(row["expected_statement_id"]) or not isinstance(row["costs"],dict) or set(row["costs"])!=set(ORDER_COST_CATEGORIES)):
            return False
        for entries in row["costs"].values():
            if entries is None: continue
            if not isinstance(entries,list) or len(entries)>10: return False
            for item in entries:
                if not isinstance(item,dict) or not (set(item)=={"expense_id"} and opaque(item["expense_id"]) or set(item)=={"receipt_ref","amount_minor"} and opaque(item["receipt_ref"]) and type(item["amount_minor"]) is int and 0<item["amount_minor"]<10**12): return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError): return False


def owner_cost_coordinates(action, payload):
    if action != "business_admin@v1" or payload.get("op") != "order_cost_statement" or payload.get("channel") != "web" or not isinstance(payload.get("arg"),str) or len(payload["arg"])>16000: return None
    try:
        row=json.loads(payload["arg"])
        return row if valid_order_cost_request(row) else None
    except ValueError: return None


def allowed_owner_cost_command(action,payload):
    return owner_cost_coordinates(action,payload) is not None and _owner_web_identity(payload) and payload["meta"]["authenticated_command"].get("principal_kind")=="user"


def _owner_sales_arg(action, payload, op):
    meta, arg = payload.get("meta"), payload.get("arg")
    proof = meta.get("authenticated_command") if isinstance(meta, dict) else None
    if not (isinstance(proof, dict) and action == "sales_pipeline@v1" and payload.get("op") == op
            and payload.get("channel") == "web" and not set(payload) - _DRAFT_SCOPE_FIELDS - {"user_id", "channel", "op", "arg"}
            and isinstance(arg, str) and 0 < len(arg) <= 1024
            and payload.get("actor_id") == payload.get("user_id") == meta.get("actor_id") == proof.get("subject") and bool(payload.get("user_id"))
            and payload.get("business_id") == proof.get("business_id") and proof.get("source") == "authenticated_api"
            and "owner" in (meta.get("role_ids") or [])):
        return None
    try:
        row = json.loads(arg)
        return row if isinstance(row, dict) else None
    except (ValueError, TypeError):
        return None


def crm_next_coordinates(action, payload):
    """Authenticated owner-local scheduling command only; no messaging or other CRM mutation."""
    from contracts.lead import CRM_NEXT_ACTIONS

    row = _owner_sales_arg(action, payload, "crm_next")
    required = {"lead_id", "expected_updated_at_ms"}
    if not (row and payload["meta"]["authenticated_command"].get("principal_kind") == "user" and required <= set(row)
            and isinstance(row["lead_id"], str) and 0 < len(row["lead_id"]) <= 200 and row["lead_id"] == row["lead_id"].strip()
            and type(row["expected_updated_at_ms"]) is int and 0 <= row["expected_updated_at_ms"] <= 253402300799999):
        return None
    if set(row) == required | {"next_contact_at_ms"}:
        at = row["next_contact_at_ms"]
        return row if at is None or type(at) is int and 0 < at <= 253402300799999 else None
    local_fields = required | {"local_start", "timezone", "next_contact_action"}
    if "growth_review" in row:
        if not (set(row) == local_fields | {"growth_review"} and isinstance(row["growth_review"], str) and re.fullmatch(r"[0-9a-f]{64}",row["growth_review"]) and row["next_contact_action"] == "clarify_need" and row["local_start"] is not None):
            return None
        local_fields.add("growth_review")
    if set(row) == local_fields and isinstance(row["timezone"], str) and 0 < len(row["timezone"]) <= 100:
        start, purpose = row["local_start"], row["next_contact_action"]
        if start is None and purpose is None or isinstance(start, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", start) and isinstance(purpose, str) and purpose in CRM_NEXT_ACTIONS:
            return row
    return None


CRM_OWNER_WORK_FIELDS = {"crm_stage": "stage", "crm_assign": "assignee", "crm_note": "note", "crm_take": None}

def crm_owner_work_coordinates(action, payload):
    """Exact owner-local work coordinates; neither free text nor outbound delivery."""
    if row := crm_next_coordinates(action, payload):
        return row
    from contracts.lead import CRM_LEAD_STAGES
    op = payload.get("op")
    fields = CRM_OWNER_WORK_FIELDS
    if not isinstance(op, str) or op not in fields:
        return None
    row = _owner_sales_arg(action, payload, op)
    if not (row and payload["meta"]["authenticated_command"].get("principal_kind") == "user" and set(row) == {"lead_id", "expected_updated_at_ms"} | ({fields[op]} if fields[op] else set()) and isinstance(row["lead_id"], str) and 0 < len(row["lead_id"]) <= 200 and row["lead_id"] == row["lead_id"].strip() and type(row["expected_updated_at_ms"]) is int and 0 <= row["expected_updated_at_ms"] <= 253402300799999):
        return None
    value = row.get(fields[op])
    if (op == "crm_take" or op == "crm_stage" and isinstance(value, str) and value in CRM_LEAD_STAGES
            or op == "crm_assign" and isinstance(value, str) and len(value) <= 120 and value == value.strip()
            or op == "crm_note" and isinstance(value, str) and 0 < len(value) <= 500 and value.strip()):
        return row
    return None


def sales_ai_source_coordinates(action, payload):
    """Only opaque current-source coordinates; free text or provider options cannot enter."""
    row = _owner_sales_arg(action, payload, "crm_ai_draft")
    if row and payload["meta"]["authenticated_command"].get("principal_kind") != "user":
        return None
    if row and set(row) == {"lead_id", "customer_id", "source_digest", "review_context"} and all(isinstance(row[k],str) and 0 < len(row[k]) <= 200 and row[k] == row[k].strip() for k in ("lead_id","customer_id")) and all(isinstance(row[k],str) and len(row[k]) == 64 and all(c in "0123456789abcdef" for c in row[k]) for k in ("source_digest","review_context")):
        return row
    return None

def allowed_experiment_command(action, payload):
    if action == "create_experiment@v1":
        return payload.get("draft_only") is True and allowed_experiment_draft(payload)
    fingerprint, experiment_id = payload.get("expected_plan_fingerprint"), payload.get("experiment_id")
    return (action == "discard_experiment_draft@v1" and not set(payload) - _DRAFT_SCOPE_FIELDS - {"experiment_id", "expected_plan_fingerprint", "confirmed_discard"}
            and payload.get("confirmed_discard") is True and isinstance(experiment_id, str) and experiment_id.startswith("exp_")
            and len(experiment_id) == 36 and isinstance(fingerprint, str) and len(fingerprint) == 64
            and all(c in "0123456789abcdef" for c in experiment_id[4:] + fingerprint))
