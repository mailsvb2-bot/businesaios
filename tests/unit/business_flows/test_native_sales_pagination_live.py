"""Actual native cockpit navigation and scoped mutation over isolated event stores."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from application.business_flows import customer_timeline, sales
from application.business_flows.projection import flow_rows
from application.business_flows.sales_inbound import record_message
from application.organization.registry import OrganizationRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
from runtime.messaging import CHANNEL_SPECS
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_scoped_native_pages_and_exact_handoff_completion(tmp_path, monkeypatch, backend):
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED","1")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED","1")
    monkeypatch.setenv("ADMIN_USER_IDS","")
    if backend == "postgres":
        from runtime.platform.event_store.postgres_event_store import PostgresEventStore
        from runtime.platform.postgres_migration_runner import apply_postgres_migrations

        dsn=os.getenv("BAI_TEST_STAGE48_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated stage48 PostgreSQL DSN not supplied")
        parsed=urlparse(dsn)
        assert (parsed.hostname,parsed.username,parsed.path)==("127.0.0.1","bai_stage48","/bai_stage48_proof")
        apply_postgres_migrations(dsn)
        factory=PostgresEventStore(dsn,enabled=True)
    else:
        factory=SqliteEventStore(str(tmp_path/"native-pages.sqlite"))
    tenant, actor, customer = "tenant-pages-"+uuid4().hex,"owner-pages","48001"
    now=int(time.time()*1000)-1000
    sent=[]
    with factory as store:
        org=OrganizationRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
        for bid in ("own","foreign"):
            org.create(tenant_id=tenant,business_id=bid,organization_id=bid,name=bid,idempotency_key=bid)
            store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"root",
                "payload":{"business_id":bid,"target_user_id":actor,"role":"owner","enabled":True}})
        def add_fact(bid, fact, who=actor):
            store.append_event({"tenant_id":tenant,"user_id":who,"event_type":"sales_pipeline@v1",
                "timestamp_ms":now,"payload":{**fact,"business_id":bid,"tenant_id":tenant}})
        def state(bid):
            return sales.replay([p for _,p in flow_rows(store,tenant_id=tenant,business_id=bid,event_type="sales_pipeline@v1",strict=True)])
        def seed(bid,index,closed=False):
            facts=[p for _,p in flow_rows(store,tenant_id=tenant,business_id=bid,event_type="sales_pipeline@v1",strict=True)]
            subject=customer if not closed else str(48100+index)
            fact=record_message(facts,channel="telegram",subject=subject,name=f"{bid} {'closed' if closed else 'open'} {index}",
                source_ref=f"{bid}-{'closed' if closed else 'open'}-{index}",event_id=f"{bid}-{closed}-{index}",text="Synthetic inquiry",ai_allowed=False)
            add_fact(bid,fact,subject)
            lid=fact["lead_id"]
            add_fact(bid,sales.apply_event(state(bid),f"{lid} handoff"))
            if closed:
                add_fact(bid,sales.apply_event(state(bid),f"{lid} paid"))
            return lid
        own={seed("own",i) for i in range(11)}
        closed=[seed("own",i,closed=True) for i in range(9)]
        foreign=seed("foreign",0)
        def track(**kw):
            store.append_event({"tenant_id":tenant,"event_type":kw["event_type"],"user_id":kw["user_id"],"payload":kw["payload"]})
            return {"ok":True}
        def send(**kw):
            sent.append(kw)
            if kw.get("track_event_type"):
                track(event_type=kw["track_event_type"],payload=kw["track_payload"],user_id=kw["user_id"])
            return {"ok":True,"router_evidence":{"source":kw.get("channel","telegram"),"message_id":len(sent)}}
        effects=SimpleNamespace(send_message=send,track_event=track)
        def screen(callback,channel="telegram",bid="own"):
            env=SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex,correlation_id=uuid4().hex))
            result=handle_business_ops_summary({"tenant_id":tenant,"business_id":bid,"user_id":actor,"channel":channel,
                "provider_account_id":"isolated-"+channel,"conversation_ref":actor,"op":"cockpit","arg":callback},
                effects,env,event_store=store)
            assert result["ok"],result
            message=sent[-1]
            return message["text"],[b["callback_data"] for row in (message.get("reply_markup") or {}).get("inline_keyboard",[]) for b in row]
        def pages(root,next_prefix,count,channel):
            out=[]
            callback=root
            for i in range(count):
                text,buttons=screen(callback,channel)
                assert f"Страница {i+1}/{count}" in text and "foreign open" not in text
                card_buttons=[b for row in (sent[-1].get("reply_markup") or {}).get("inline_keyboard",[]) for b in row
                    if b["callback_data"].startswith("cpm:sales-lead:") and (not root.startswith("cpm:customer:") or b["text"].startswith("💬"))]
                out.extend(b["callback_data"].rsplit(":",1)[1] for b in card_buttons)
                assert len(buttons)==len(set(buttons))
                assert all(len(c.encode())<=64 for c in buttons)
                if i+1<count:
                    callback=next_prefix+":"+str(i+1)
                    assert callback in buttons
            assert len(out)==len(set(out))
            return out
        # All canonical channel contexts except the non-messenger API. The
        # injected transport proves the cockpit contract, not provider live delivery.
        for channel in (name for name in CHANNEL_SPECS if name != "api"):
            assert set(pages("cpm:sales","cpm:sales",2,channel))==own
            assert pages("cpm:sales-recent","cpm:sales-recent",2,channel)==list(reversed(closed))
            assert set(pages("cpm:sales-handoffs","cpm:sales-handoffs",3,channel))==own
            root="cpm:customer:"+customer
            assert set(pages(root,"cpm:customer:"+customer_timeline.opaque_customer_ref(customer),3,channel))==own
        _, buttons=screen("cpm:sales-handoffs:2")
        callback=next(c for c in buttons if c.startswith("cpm:sales-ev:"))
        selected=callback.split(":")[2]
        screen(callback)
        assert not state("own").leads[selected].handoff_open
        assert state("foreign").leads[foreign].handoff_open
        assert selected not in pages("cpm:sales-handoffs","cpm:sales-handoffs",3,"telegram")
        assert "неактуальна" in screen("cpm:sales-lead:"+foreign)[0]
        assert "неактуальна" in screen("cpm:sales:100")[0]
        assert "неактуальна" in screen("cpm:customer:"+customer_timeline.opaque_customer_ref(customer)+":99")[0]
