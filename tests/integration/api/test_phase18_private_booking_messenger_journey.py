"""Private signed native booking text journey; provider calls always use fixture transport."""
from __future__ import annotations

import json
import re
import time
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_catalog import provider_map
from application.business_autonomy.provider_messaging_binding import (
    PRIVATE_CUSTOMER_REPLY_RECIPIENTS,
    private_program_account,
)
from application.business_flows import bookings as bk
from application.business_flows import event_notifications as booking_delivery
from application.business_flows import partners as pt
from application.business_flows.projection import flow_payloads
from application.lead.registry import LeadRegistry
from contracts.messaging_channels import slack_event_account
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from crm.customer_registry import CustomerRegistry
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from execution.approval_execution_gate import ApprovalExecutionGate
from execution.approval_policy_engine import ApprovalPolicyEngine
from governance.approval_contract import ApprovalDecision, ApprovalOutcome
from governance.approval_store import InMemoryApprovalStore
from governance.approval_workflow import ApprovalWorkflow
from governance.change_control_policy import ChangeControlPolicy
from governance.rbac_contract import RoleId
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.provider_inbound_webhook_service import ProviderInboundWebhookService
from runtime.business_autonomy.provider_live_sync_runtime import ProviderLiveSyncRuntime
from runtime.business_autonomy.provider_queue_execution import ProviderQueueExecutionRuntime
from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor
from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
from runtime.handler_impl.domains.business_flow_ops import handle_bookings
from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
from runtime.messaging.bridge import _bind_native_provider_context
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from runtime.messaging.outbound_message import OutboundMessage
from runtime.queue.job_store_sqlite import SqliteJobStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault
from tests.integration.api.test_phase18_private_program_messenger_journey import _request, _signature
from tests.unit.p5.test_p5_5_business_role_bindings import Effects, _store

SCOPE = {"tenant_id": "t", "business_id": "b1"}


@pytest.mark.parametrize("channel", sorted(PRIVATE_CUSTOMER_REPLY_RECIPIENTS))
@pytest.mark.parametrize("referral", [False, True])
def test_private_booking_text_and_delayed_delivery(channel, referral, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_SAFETY_SIGNING_SECRET", "test-private-booking-signing")
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    store, claims, vault = _store("b1", "b2"), InMemoryIdempotencyStore(), InMemorySecretVault()
    provider = provider_map()[channel + "_messaging"]
    signing_field, account_field, configured = {
        "line": ("channel_secret", "bot_user_id", "LINEBOT"), "viber": ("auth_token", "auth_token", "vendor-signature-test"),
        "instagram": ("app_secret", "ig_user_id", "900"), "messenger": ("app_secret", "page_id", "900"),
        "slack": ("webhook_secret", "team_id", "T01"),
    }[channel]
    secret="vendor-signature-test"
    for business in ("b1","b2"):
        for name,value in {signing_field:secret,account_field:configured,"webhook_secret":secret if channel=="slack" else "bridge-key","api_app_id":"A01","bot_token":"xoxb-test","access_token":"fixture-token","channel_access_token":"fixture-token","sender_name":"Fixture","verify_token":"fixture-token"}.items():
            vault.seed_plaintext(ref=SecretRef(tenant_id="t",connector_id=provider.connector_id,scope=business,secret_name=f"{provider.connector_id}.{name}"),plaintext=value)
    now=int(time.time()*1000)
    def fact(business, body):
        store.append({"tenant_id":"t","event_type":"bookings@v1","user_id":"owner","timestamp_ms":now,"payload":{"business_id":business,**body}})
    def facts(business="b1"):
        return flow_payloads(store,tenant_id="t",business_id=business,event_type="bookings@v1")
    for business in ("b1","b2"):
        fact(business,{"step":"slot_opened","slot_id":"shared","title":"Local service" if business=="b1" else "Foreign service","duration_min":60,"starts_at_ms":now+3*86400000})
    partner = pt.parse_partner("Fixture partner | wellness | 1 | existing | @fixture")
    partner_id = partner["partner_id"]
    for business in ("b1", "b2"):
        store.append({"tenant_id":"t","event_type":"partners@v1","user_id":"owner","timestamp_ms":now,"payload":{**partner,"business_id":business}})
    referral_token = pt.referral_token("t",partner_id,"b1")
    start = "/start cpg_" + referral_token if referral else "/slots"
    customers=CustomerRegistry(event_store=store,idempotency_store=claims,pii_vault=vault)
    conversations=ConversationRegistry(event_store=store,idempotency_store=claims,customer_registry=customers)
    messages=MessageRegistry(event_store=store,idempotency_store=claims)
    lead_registry=LeadRegistry(event_store=store,idempotency_store=claims)
    fx,archived,actions=Effects(store),{},[]
    actor="U100" if channel=="slack" else "100"
    dm="D01" if channel=="slack" else actor
    account=slack_event_account(configured,"A01",dm) if channel=="slack" else private_program_account(channel,configured)
    class Core:
        def issue(self,state):
            action=UnifiedTelegramPolicyV3(admin_user_ids=()).propose(state);actions.append(action)
            env=SimpleNamespace(decision=SimpleNamespace(decision_id="dec-"+state.transport_message_id,correlation_id=state.correlation_id or "test",action=action.action,payload=action.payload))
            archived[env.decision.decision_id]=env
            return env
    class Executor:
        def execute(self,env):
            if env.decision.action != "bookings@v1": return {"ok":True}
            return handle_bookings({"tenant_id":"t",**env.decision.payload},fx,env,event_store=store,now_ms=now)
    ingress=ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),replay_guard=ProviderWebhookReplayGuard(claims),customer_registry=customers,conversation_registry=conversations,message_registry=messages,lead_registry=lead_registry,inbound_processor=ProviderWebhookInboundProcessor(decision_core=Core(),executor=Executor()))
    class Handler:
        def ingest_provider_webhook(self,*,payload):
            result=ingress.ingest(provider=provider,tenant_id=payload["tenant_id"],business_id=payload["business_id"],body=payload["body"] if isinstance(payload["body"],bytes) else payload["body"].encode(),headers=payload["headers"],event_key=payload["event_key"],owner_id=payload["owner_id"],topic=payload["topic"])
            return {"status":result.status,"accepted":result.accepted,"transport_ack_safe":ingress.transport_ack_safe(result)}
    router=APIRouter();register_provider_webhook_routes(router=router,provider_admin_handlers=Handler());app=FastAPI();app.include_router(router)
    approvals=InMemoryApprovalStore();workflow=ApprovalWorkflow(store=approvals)
    guard=ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()),approval_workflow=workflow),approval_store=approvals)
    captured,wire_calls={},[]
    class Transport:
        def execute(self,**kw):
            wire_calls.append(kw);return {"parsed_response":{"ok":True,"resource_id":"fixture-ack"}}
    runtime=ProviderLiveSyncRuntime(vault,transports={provider.provider_key:Transport()},write_guard=guard,customer_event_store=store)
    queue=ProviderQueueExecutionRuntime(vault,runtime,store=SqliteJobStore(tmp_path/"jobs.db"),write_guard=guard,customer_event_store=store)
    class Service:
        provider_registry=provider_map()
        def execute_queued_provider_sync(self,*,provider_key,worker_id,**kw):
            captured.update(kw);result=queue.enqueue_sync(provider=self.provider_registry[provider_key],**kw)
            return {"dispatch":vars(result)}
    def request_delivery(card):
        out=OutboundMessage(**{k:card[k] for k in ("decision_id","correlation_id","tenant_id","business_id","user_id","channel","text","track_payload")})
        requested=_NativeProviderQueueAdapter(channel,service_factory=Service).send(_bind_native_provider_context(out))
        assert not requested.ok and requested.mode=="approval_required",requested
        payload=captured["payload"];binding=captured["approval_completion_context"]
        assert payload[PRIVATE_CUSTOMER_REPLY_RECIPIENTS[channel]]==dm
        assert payload["provider_account_id"]==account
        aid=requested.detail["approval_id"]
        workflow.evaluate(ApprovalDecision(approval_id=aid,tenant_id="t",actor_id="owner",role_id=RoleId.OWNER,outcome=ApprovalOutcome.APPROVE,rationale="test"))
        payload["_approval"]["approval_id"]=aid
        return aid,payload,binding
    def enqueue(payload,binding):return queue.enqueue_sync(provider=provider,operation="message_send",mode="live",**SCOPE,payload=payload,approval_completion_context=binding)
    with TestClient(app,base_url="https://testserver",raise_server_exceptions=False) as client:
        seq=0
        def post(text,*,who=actor,business="b1",invalid=False,wrong=False,repeat=None,bridge=False,rotate=False,alternate_dm=False):
            nonlocal seq
            seq+=1;raw=_request(channel,who,text,repeat or seq,wrong=wrong)
            if channel=="slack" and who=="U200":
                raw["event"]["channel"]="D03"  # Different staff identity uses its own real-shaped DM.
            if alternate_dm:
                raw["event"]["channel"]="D02"
            if rotate and channel=="line": raw["destination"]="ROTATED-BOT"
            elif rotate and channel in {"instagram","messenger"}: raw["entry"][0]["id"]=raw["entry"][0]["messaging"][0]["recipient"]["id"]="901"
            body=json.dumps(raw,sort_keys=True).encode()
            hs=_signature(channel,body,"wrong" if invalid else "rotated-secret" if rotate and channel=="viber" else secret) if not bridge else {"X-BusinessAIOS-Webhook-Secret":"bridge-key"}
            return client.post(f"/providers/webhook/t/{business}/{provider.provider_key}",content=body,headers=hs)
        assert post(start,invalid=True).status_code==403 and not actions
        if referral:
            staff = "U200" if channel=="slack" else "200"
            store.append({"tenant_id":"t","event_type":"admin_role_set","user_id":"owner","timestamp_ms":now,"payload":{"target_user_id":staff,"role":"owner","business_id":"b1","enabled":True}})
            for attack in ({"wrong":True},{"bridge":True}):
                post(start,**attack)
                assert pt.verified_referral_counts(facts(),partner_id)==(0,0,0)
                assert CustomerRegistry.active_identity_owner(store,**SCOPE,channel=channel,external_subject=actor) is None
            post(start,business="b2")
            assert pt.verified_referral_counts(facts(),partner_id)==(0,0,0)
            post(start,who=staff)  # actual durable staff role must not count as a visitor
            assert pt.verified_referral_counts(facts(),partner_id)==(0,0,0)
        assert post(start).status_code==200
        listing=fx.sent[-1];assert listing["reply_markup"] is None and "Local service" in listing["text"] and "Foreign service" not in listing["text"]
        token=re.search(r"bk:ref:[a-f0-9]{12}:[a-f0-9]{20}" if referral else r"bk:book:[a-f0-9]{20}",listing["text"])[0]
        customer=CustomerRegistry.active_identity_owner(store,**SCOPE,channel=channel,external_subject=actor,provider_account_id=account)
        assert customer and listing["track_payload"]["_program_customer_reply"]["customer_id"]==customer
        if referral:
            assert pt.verified_referral_counts(facts(),partner_id)==(1,1,0)
            assert post(start).status_code==200
            leads=[lead for lead in lead_registry.list_for_business(**SCOPE) if lead.customer_id==customer]
            assert len(leads)==1
            visit=next(p for p in facts() if p.get("step")=="partner_referral_opened")
            assert visit["crm_lead_id"]==leads[0].lead_id and visit["crm_customer_id"]==customer
            assert not [p for p in flow_payloads(store,tenant_id="t",business_id="b1",event_type="sales_pipeline@v1") if p.get("origin")=="partner_referral"]
            assert pt.verified_referral_counts(facts(),partner_id)==(1,1,0)
        read_aid,read_payload,read_binding=request_delivery(listing)
        read_job=enqueue(read_payload,read_binding);assert read_job.queued,read_job
        queue.tick(provider_registry=provider_map(),tenant_id="t",job_id=read_job.job_id);assert len(wire_calls)==1
        for attack in ({"who":"U101" if channel=="slack" else "101"},{"business":"b2"},{"wrong":True},{"bridge":True}):
            post(token,**attack)
            assert bk.replay(facts())["shared"].status=="open" and bk.replay(facts("b2"))["shared"].status=="open"
        if referral:
            if channel=="slack":
                post(token,alternate_dm=True)
            else:
                new_account={"line":"ROTATED-BOT","instagram":"901","messenger":"901","viber":"rotated-secret"}[channel]
                ref=SecretRef(tenant_id="t",connector_id=provider.connector_id,scope="b1",secret_name=f"{provider.connector_id}.{account_field}")
                vault.seed_plaintext(ref=ref,plaintext=new_account)
                post(token,rotate=True)
                vault.seed_plaintext(ref=ref,plaintext=configured)
            assert bk.replay(facts())["shared"].status=="open"
            assert pt.verified_referral_counts(facts(),partner_id)==(1,1,0)
            assert len([lead for lead in lead_registry.list_for_business(**SCOPE) if lead.customer_id==customer])==1
        assert post(token).status_code==200
        booked=fx.sent[-1];assert "Вы записаны:" in booked["text"]
        booked_slot=bk.replay(facts())["shared"];assert booked_slot.status=="booked" and bk.booking_native_route(booked_slot.customer_id)==(channel,account,actor) and bk.private_booking_active(store,"t","b1",booked_slot.customer_id)
        assert post(token,repeat=seq).status_code==200 and len([p for p in facts() if p["step"]=="booked"])==1
        if referral:
            assert pt.verified_referral_counts(facts(),partner_id)==(1,1,1)
            assert next(p for p in facts() if p.get("step")=="booked")["crm_lead_id"]==leads[0].lead_id
            assert pt.verified_referral_counts([{**p,"crm_lead_id":"foreign"} if p.get("step")=="booked" else p for p in facts()],partner_id)==(1,1,0)
            assert pt.verified_referral_counts(facts("b2"),partner_id)==(0,0,0)
        aid,payload,binding=request_delivery(booked)
        assert set(binding)=={"booking_notice"}
        delayed=enqueue(payload,binding);assert delayed.queued,delayed
        assert post("/my_bookings").status_code==200
        cancel=re.search(r"bk:cancel:[a-f0-9]{20}",fx.sent[-1]["text"])[0]
        assert post(cancel).status_code==200 and "Подтвердите отмену" in fx.sent[-1]["text"]
        confirm=re.search(r"bk:confirm:[a-f0-9]{20}",fx.sent[-1]["text"])[0]
        assert post(confirm).status_code==200 and "Запись отменена" in fx.sent[-1]["text"]
        assert bk.replay(facts())["shared"].status=="open"
        queue.tick(provider_registry=provider_map(),tenant_id="t",job_id=delayed.job_id);assert len(wire_calls)==1
        cancel_aid,cancel_payload,cancel_binding=request_delivery(fx.sent[-1]);assert set(cancel_binding)=={"booking_notice"}
        resume=ProviderAdminRouteHandlers(service_factory=lambda **_:Service(),approval_store_factory=lambda:approvals,decision_loader=lambda **kw:archived[kw["decision_id"]],customer_event_store=store)
        result=resume.resume_approved_message(tenant_id="t",approval_id=cancel_aid)
        cancel_job=result["execution"]["dispatch"];assert cancel_job["queued"],cancel_job
        queue.tick(provider_registry=provider_map(),tenant_id="t",job_id=cancel_job["job_id"]);assert len(wire_calls)==2
        assert post(token).status_code==200 and bk.replay(facts())["shared"].status=="open"
        if referral:
            assert post(start).status_code==200
            fresh=re.search(r"bk:ref:[a-f0-9]{12}:[a-f0-9]{20}",fx.sent[-1]["text"])[0]
            assert fresh!=token
            for withdrawal in ({"step":"partner_status","status":"declined"},{"step":"partner_removed"}):
                store.append({"tenant_id":"t","event_type":"partners@v1","user_id":"owner","timestamp_ms":now+1000,"payload":{**withdrawal,"partner_id":partner_id,"business_id":"b1"}})
                assert post(fresh).status_code==200 and bk.replay(facts())["shared"].status=="open"
            assert pt.verified_referral_counts(facts(),partner_id)==(1,1,1)
        # Positive provider receipt on the same canonical native scheduler/queue, with read-only owner projection.
        from application.business_flows.event_notifications import booking_reminder_review
        from runtime.business_autonomy.provider_sync_history import ProviderSyncHistory
        fact("b1",{"step":"slot_opened","slot_id":"accepted","title":"Accepted service","duration_min":60,"starts_at_ms":now+4*3600000})
        assert post("/slots").status_code==200
        accepted_code=re.search(r"bk:book:[a-f0-9]{20}",fx.sent[-1]["text"])[0]
        assert post(accepted_code).status_code==200
        accepted_slot=bk.replay(facts())["accepted"]
        assert accepted_slot.status=="booked"
        assert post("/my_bookings").status_code==200 and "Напоминание" in fx.sent[-1]["text"]
        _,accepted_payload,accepted_binding=request_delivery(fx.sent[-1])
        accepted_job=enqueue(accepted_payload,accepted_binding)
        assert accepted_job.queued and accepted_job.job_id==booking_delivery.native_reminder_job(accepted_slot,1440,"t","b1")[1]
        def review(slot):
            [row]=booking_reminder_review(store,"t","b1",[slot],facts(),now_ms=int(time.time()*1000),
                read_history=ProviderSyncHistory().find_for_queue_jobs)
            return row
        before=review(accepted_slot)
        assert before["offsets"][0]["status"] in {"unconfirmed","local_recorded"}
        queue.tick(provider_registry=provider_map(),tenant_id="t",job_id=accepted_job.job_id)
        assert len(wire_calls)==3
        after=review(accepted_slot)
        assert after["offsets"][0]["status"]=="provider_accepted" and after["channel"]==channel
        assert after["offsets"][1]["status"]=="future" and after["offsets"][2]["status"]=="future"
        assert set(after)=={"slot_id","revision","channel","route_available","offsets"}
        assert all(set(o)=={"minutes","due_at_ms","status"} for o in after["offsets"])
        assert after==review(accepted_slot) and len(wire_calls)==3

        # A due reminder is bound to the exact same current CRM/private account; an archived customer
        # between approval and queue execution must suppress the provider call, without freeing the slot.
        fact("b1",{"step":"slot_opened","slot_id":"due","title":"Due service","duration_min":60,"starts_at_ms":now+2*3600000})
        assert post("/slots").status_code==200
        due_code=re.search(r"bk:book:[a-f0-9]{20}",fx.sent[-1]["text"])[0]
        assert post(due_code).status_code==200 and bk.replay(facts())["due"].status=="booked"
        assert post("/my_bookings").status_code==200
        reminder=fx.sent[-1];assert "Напоминание" in reminder["text"]
        reminder_aid,reminder_payload,reminder_binding=request_delivery(reminder)
        assert set(reminder_binding)=={"booking_reminder"}
        reminder_job=enqueue(reminder_payload,reminder_binding);assert reminder_job.queued,reminder_job
        customers.archive_customer(**SCOPE,customer_id=customer)
        queue.tick(provider_registry=provider_map(),tenant_id="t",job_id=reminder_job.job_id)
        assert len(wire_calls)==3 and bk.replay(facts())["due"].status=="booked"
        assert "due" in bk.inactive_imported_booking_routes(facts(),store,"t","b1",now)
        assert {o["status"] for o in review(bk.replay(facts())["due"])["offsets"]}=={"route_unavailable"}
        assert not review(bk.replay(facts())["due"])["route_available"]
        if referral:
            another=pt.parse_partner("Second fixture partner | services | 1 | existing | @fixture")
            store.append({"tenant_id":"t","event_type":"partners@v1","user_id":"owner","timestamp_ms":now+2000,"payload":{**another,"business_id":"b1"}})
            post("/start cpg_"+pt.referral_token("t",another["partner_id"],"b1"))
            assert pt.verified_referral_counts(facts(),another["partner_id"])==(0,0,0)
