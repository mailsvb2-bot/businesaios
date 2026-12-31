from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
from typing import Any

from application.lead.facts import LEAD_ARCHIVED, LEAD_CREATED, LEAD_FACT_TYPES, LEAD_UPDATED
from application.ontology import read_event_fact_rows, unique_initial_creation
from contracts.lead import CRM_TERMINAL_STAGES, Lead, LeadLifecycleStatus, LeadNotFound

CANON_LEAD_PROJECTOR = True


class LeadHistoryInvariantViolation(RuntimeError):
    pass


class LeadProjector:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, lead_id: str | None = None, include_explicit_times=False) -> list[dict[str, object]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=LEAD_FACT_TYPES, entity_id=lead_id, include_recorded=True, include_provenance=True, include_evidence=True, include_command=True, include_explicit_times=include_explicit_times,
            source_contract=("lead_registry", LeadHistoryInvariantViolation, "lead fact has noncanonical source"),
        )

    def get(self, *, tenant_id: str, business_id: str, lead_id: str) -> Lead:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        return self._project(facts, tenant_id, business_id, lead_id)[0]

    @staticmethod
    def _stage_evidence(row):
        when, observed, recorded = (row[k] for k in ("event_time_ms", "observed_at_ms", "recorded_at_ms"))
        return (row["fact_id"], recorded) if row["fact_id"] and 0 < when <= observed <= recorded else None

    @staticmethod
    def _project(facts, tenant_id, business_id, lead_id):
        if not facts:
            raise LeadNotFound(f"lead not found: {lead_id}")
        created = unique_initial_creation(facts, LEAD_CREATED, missing=LeadNotFound(f"lead not found: {lead_id}"), violation=LeadHistoryInvariantViolation("lead history must begin with exactly one create fact"))
        payload = dict(created["payload"])
        lead = Lead(
            lead_id=str(lead_id), tenant_id=str(tenant_id), business_id=str(business_id),
            source=payload.get("source"), status=payload.get("status"),
            customer_id=payload.get("customer_id"),
            conversation_id=payload.get("conversation_id"), origin_message_id=payload.get("origin_message_id"),
            channel=payload.get("channel"),
            created_at_ms=int(created["event_time_ms"]), updated_at_ms=int(created["event_time_ms"]),
        )
        creation = LeadProjector._stage_evidence(created)
        qualified = [creation] if lead.status == "qualified" and creation else []
        stage_fact = created["fact_id"]
        through = max(int(created["event_time_ms"]), int(created["observed_at_ms"]))
        loss = ("unknown", None, stage_fact, int(created["event_time_ms"]), through)
        for row in facts[1:]:
            if lead.lifecycle_status is LeadLifecycleStatus.ARCHIVED:
                raise LeadHistoryInvariantViolation("lead history continues after archive")
            when = int(row["event_time_ms"])
            through = max(through, when, int(row["observed_at_ms"]))
            if row["fact_type"] == LEAD_UPDATED:
                update = dict(row["payload"])
                next_source = update.get("source", lead.source)
                if lead.source is not None and next_source != lead.source:
                    raise LeadHistoryInvariantViolation("lead source cannot be rewritten")
                if any(name in update and update[name] != getattr(lead, name)
                       for name in ("customer_id", "conversation_id", "channel", "origin_message_id")):
                    raise LeadHistoryInvariantViolation("commercial lead binding cannot be rewritten")
                next_status = update.get("status", lead.status)
                if next_status != lead.status:
                    if next_status == "qualified" and (receipt := LeadProjector._stage_evidence(row)):
                        qualified.append(receipt)
                    if next_status == "lost":
                        prior = lead.status if lead.status in {"new", "contacted", "qualified", "offer_presented"} and stage_fact else "unknown"
                        loss = (prior, stage_fact if prior != "unknown" else None, row["fact_id"], when, through)
                    stage_fact = row["fact_id"]
                next_at = None if next_status in CRM_TERMINAL_STAGES else update.get("next_contact_at_ms", lead.next_contact_at_ms)
                next_action = update.get("next_contact_action", None if "next_contact_at_ms" in update else lead.next_contact_action) if next_at is not None else None
                lead = replace(
                    lead, source=next_source, status=next_status,
                    assignee=update.get("assignee", lead.assignee) or None,
                    next_contact_at_ms=next_at, next_contact_action=next_action,
                    updated_at_ms=max(lead.updated_at_ms, when),
                )
            elif row["fact_type"] == LEAD_ARCHIVED:
                lead = replace(
                    lead, lifecycle_status=LeadLifecycleStatus.ARCHIVED, next_contact_at_ms=None, next_contact_action=None,
                    updated_at_ms=max(lead.updated_at_ms, when), archived_at_ms=when,
                )
        return lead, loss if lead.status == "lost" else None, (creation, tuple(qualified))

    def notes(self, *, tenant_id: str, business_id: str, lead_id: str, limit: int = 20, offset: int = 0, expected_updated_at_ms: int | None = None) -> list[dict[str, object]]:
        """Owner/staff notes newest first; optional revision is validated against the same fact snapshot.
        Legacy preview callers may omit the revision."""
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        if expected_updated_at_ms is not None:
            lead = self._project(facts, tenant_id, business_id, lead_id)[0]
            if not (lead.customer_id and lead.conversation_id and lead.channel):
                raise LeadNotFound("commercial_lead_not_found")
            if lead.updated_at_ms != expected_updated_at_ms:
                raise ValueError("commercial_lead_notes_revision_changed")
        rows = [{"text": str(row["payload"]["note"]), "at_ms": int(row["event_time_ms"]), "by": row["payload"].get("note_by")}
                for row in facts
                if row["fact_type"] == LEAD_UPDATED and row["payload"].get("note")]
        return rows[::-1][max(0, offset):max(0, offset) + max(1, int(limit))]

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Lead, ...]:
        return tuple(lead for lead, _ in self.list_with_loss_stage(tenant_id=tenant_id, business_id=business_id))

    def list_with_loss_stage(self, *, tenant_id: str, business_id: str):
        """One scoped fact snapshot, including the last actual transition into loss."""
        return tuple(row[:2] for row in self.commercial_history(tenant_id=tenant_id, business_id=business_id))

    def commercial_history(self, *, tenant_id: str, business_id: str, include_known_creation=False):
        """Same projection with exact creation/qualified facts for a mature cohort."""
        grouped = defaultdict(list)
        for row in self._facts(tenant_id=tenant_id, business_id=business_id, include_explicit_times=include_known_creation):
            grouped[str(row["entity_id"])].append(row)
        history = tuple(self._project(grouped[value], tenant_id, business_id, value) for value in sorted(grouped))
        return (history, {rows[0]["fact_id"] for rows in grouped.values() if rows[0].get("explicit_times") is True}) if include_known_creation else history


    def growth_review_history(self, *, tenant_id, business_id, actor, commercial_history, orders, now_ms, review_scope=None, history_page=0, capture_fact=None, capture_page=0):
        """Owner-confirmed CRM review tasks with later chronological facts, never causal attribution."""
        from application.decisioning.authenticated_command import mature_work_binding

        rows = self._facts(tenant_id=tenant_id,business_id=business_id)
        facts = {row["fact_id"]:row for row in rows}
        leads = {lead.lead_id:(lead,qual) for lead,_,(_,qual) in commercial_history}
        invoices = Counter(order["invoice_id"] for order in orders)
        result, seen = [], set()
        for row in rows:
            fp = row["provenance"].get("growth_review")
            lead_id = row["entity_id"]
            if not fp or row["actor_id"]!=actor or row["fact_type"]!=LEAD_UPDATED or row["payload"].get("next_contact_action")!="clarify_need" or not self._stage_evidence(row):
                continue
            binding = mature_work_binding(self._events,tenant_id,business_id,actor,fp,lead_id)
            work_at = row["recorded_at_ms"]
            if (not binding or row["provenance"]!=binding or row["evidence_ids"]!=(binding["generation_event_id"],)
                    or not str(row["decision_id"] or "").startswith("api-command:"+tenant_id+":") or not binding["plan_created_ms"]<work_at<=now_ms
                    or (fp,lead_id) in seen or lead_id not in leads):
                continue
            seen.add((fp,lead_id))
            lead, qualifiers = leads[lead_id]
            cutoff = min(now_ms,work_at+30*86_400_000)
            qualified = min((q for q in qualifiers if work_at<facts[q[0]]["event_time_ms"]<=q[1]<=cutoff),key=lambda q:q[1],default=None)
            candidates = [o for o in orders if qualified and o["lead_id"]==lead_id and o["customer_id"]==lead.customer_id
                and type(o["order_created_at_ms"]) is int and qualified[1]<o["order_created_at_ms"]<=cutoff]
            captures = {o["order_id"]:o for o in candidates if invoices[o["invoice_id"]]==1 and o["strict_capture_verified"] is True and o["provider_verified"] is True
                and all(type(o.get(k)) is int for k in ("payment_proof_observed_at_ms","payment_proof_known_at_ms")) and o["order_created_at_ms"]<=o["payment_proof_observed_at_ms"]<=o["payment_proof_known_at_ms"]<=cutoff}
            unconfirmed = sorted({o["order_id"] for o in candidates if o["order_id"] not in captures and (invoices[o["invoice_id"]]!=1 or o["strict_capture_verified"] is True or o["provider_verified"] is True
                or o.get("paid_minor",0)>0 or o.get("payment_readiness_reason") in {"offering_payment_and_fulfilment_authority_unconfigured","payment_authority_unconfigured"})})
            result.append({**binding,"lead_id":lead_id,"work_fact_id":row["fact_id"],"work_at_ms":work_at,"window_end_ms":work_at+30*86_400_000,
                "qualification_fact_id":qualified[0] if qualified else None,"qualification_at_ms":qualified[1] if qualified else None,
                "captured_orders":len(captures),"currently_eligible_orders":sum(o["current_payment_eligible"] is True for o in captures.values()),"unconfirmed_capture_orders":len(unconfirmed),"unconfirmed_capture_order_ids":unconfirmed})
        result.sort(key=lambda row:(row["work_at_ms"],row["work_fact_id"]),reverse=True)
        review_completion = None
        if review_scope is not None:
            fingerprint, requested = review_scope
            # This is the exact current advisory's small candidate set, not
            # another history endpoint. The write owner rejects any prior
            # fact bound to this review, even when its confirmation is unknown.
            if (not isinstance(fingerprint, str) or len(fingerprint)!=64
                    or any(ch not in "0123456789abcdef" for ch in fingerprint)
                    or not isinstance(requested, tuple | list) or len(requested)>20
                    or any(not isinstance(value,str) or not value for value in requested)
                    or len(set(requested))!=len(requested)):
                raise LeadHistoryInvariantViolation("invalid growth completion scope")
            confirmed = {lid for fp,lid in seen if fp==fingerprint}
            recorded = {row["entity_id"] for row in rows
                        if row["provenance"].get("growth_review")==fingerprint}
            review_completion = {"growth_review":fingerprint,
                                 "completed_lead_ids":[lid for lid in requested if lid in confirmed],
                                 "blocked_lead_ids":[lid for lid in requested if lid in recorded and lid not in confirmed]}
        revision=sha256(json.dumps([tenant_id,business_id,actor,result],sort_keys=True,separators=(",",":")).encode()).hexdigest()
        visible, selected = [], None
        for row in result[history_page*50:(history_page+1)*50]:
            page = capture_page if row["work_fact_id"] == capture_fact else 0
            ids = row["unconfirmed_capture_order_ids"]
            if row["work_fact_id"] == capture_fact and page*20 < len(ids):
                selected = {"work_fact_id":capture_fact,"page":page,"total":len(ids)}
            visible.append({**row,"unconfirmed_capture_order_ids":ids[page*20:(page+1)*20]})
        return {"tenant_id":tenant_id,"business_id":business_id,"causality_proven":False,"outreach_sent":False,"rows":visible,"limited":len(result)>50,
                "history_page":{"page":history_page,"total":len(result),"revision":revision},"capture_page":selected,"review_completion":review_completion}


__all__ = ["CANON_LEAD_PROJECTOR", "LeadHistoryInvariantViolation", "LeadProjector"]
