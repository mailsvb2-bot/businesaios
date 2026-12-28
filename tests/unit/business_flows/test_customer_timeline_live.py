from application.business_flows import cockpit as cp
from application.business_flows import customer_timeline_sources as cts
from application.business_flows import sales as sl

T0 = 1_790_000_000_000


def _timed():
    return [
        (T0, {"step": "lead_inbound", "lead_id": "L1", "name": "Анна", "source": "telegram",
              "customer_id": "cust-000042", "note": "💬 хочу на йогу"}),
        (T0 + 60_000, {"step": "lead_event", "lead_id": "L1", "event": "contact", "stage": "engaged"}),
        (T0 + 120_000, {"step": "lead_inbound", "lead_id": "L2", "name": "Б", "customer_id": "other"}),
        (T0 + 180_000, {"step": "followup_optout", "lead_id": "L1"}),
    ]


def test_sales_entries_bound_to_customer_only():
    st = sl.replay([p for _, p in _timed()])
    es = cts.customer_sales_entries("cust-000042", _timed(), st)
    assert [e.title for e in es] == ["Добавлена заметка", "Новое обращение", "Связались с клиентом",
                                     "Клиент попросил не писать"]
    assert cts.customer_sales_entries("nobody", _timed(), st) == []


def test_cockpit_history_screen_shows_live_sales_facts_without_bookings():
    st = sl.replay([p for _, p in _timed()])
    snap = cp.Snapshot(sales=st, sales_rows=_timed(), now_ms=T0 + 10**6)
    text, _ = cp.render(cp.parse("cpm:cust-time:cust-000042"), snap, is_owner=True)
    assert "История клиента 000042" in text and "Связались с клиентом" in text and "хочу на йогу" in text


def test_equal_external_numbers_never_merge_customer_card_or_history_between_messengers():
    from application.business_flows import customer_timeline as ct

    rows = [(T0 + i, {"step": "lead_inbound", "lead_id": lid, "name": name, "source": channel,
                      "customer_id": "12345", "provider_account_id": account, "conversation_ref": "12345", "note": note})
            for i, (lid, name, channel, account, note) in enumerate([
                ("tg", "Telegram", "telegram", "33", "TELEGRAM_ONLY"),
                ("vk-a", "VK A", "vk", "900", "VK_A_ONLY"),
                ("vk-b", "VK B", "vk", "901", "VK_B_ONLY"),
                ("max", "MAX", "max", "900", "MAX_ONLY"),
                ("unbound", "Unbound VK", "vk", "", "UNBOUND_ONLY"),
                ("line", "LINE", "line", "account", "LINE_ONLY"),
            ])]
    st = sl.replay([p for _, p in rows]); snap = cp.Snapshot(sales=st, sales_rows=rows, now_ms=T0+1000)
    keys = [ct.lead_customer_key(lead) for lead in st.leads.values()]
    assert len(set(keys)) == len(keys)
    assert set(dict(cp.customers([], sales=st))) == set(keys)
    assert keys[:4] == ["12345", "vk:900:12345", "vk:901:12345", "max:900:12345"]
    for lid, note in [("tg", "TELEGRAM_ONLY"), ("vk-a", "VK_A_ONLY"), ("vk-b", "VK_B_ONLY"), ("max", "MAX_ONLY"), ("unbound", "UNBOUND_ONLY"), ("line", "LINE_ONLY")]:
        key = ct.lead_customer_key(st.leads[lid]); ref = ct.customer_ref(key)
        history, _ = cp.render(cp.parse("cpm:cust-time:"+ref), snap, is_owner=True)
        assert note in history
        assert all(other == note or other not in history for other in ["TELEGRAM_ONLY","VK_A_ONLY","VK_B_ONLY","MAX_ONLY","UNBOUND_ONLY","LINE_ONLY"])
        card, buttons = cp.render(cp.parse("cpm:customer:"+ref), snap, is_owner=True)
        assert st.leads[lid].name in card
        routes = [value for row in buttons for _, value in row if value.startswith("cpm:sales-lead:")]
        assert routes == ["cpm:sales-lead:"+lid]
        _, back = cp.render(cp.parse("cpm:sales-lead:"+lid), snap, is_owner=True)
        assert any(value == "cpm:customer:"+ref for row in back for _, value in row)


def test_lead_view_matches_existing_exact_native_booking_but_not_other_accounts():
    from application.business_flows import bookings as bk
    from application.business_flows import customer_timeline as ct
    row = {"step":"lead_inbound","lead_id":"vk","name":"Fixture","source":"vk","customer_id":"77","provider_account_id":"900","conversation_ref":"77","note":"SCOPED_NOTE"}
    state = sl.replay([row]); key = ct.lead_customer_key(state.leads["vk"])
    assert key == bk.booking_customer_key("77","vk","900")
    slots = [bk.Slot("s1","Exact booking",T0+1000,60,status="booked",customer_id=key),
             bk.Slot("s2","Other account",T0+2000,60,status="booked",customer_id=bk.booking_customer_key("77","vk","901"))]
    snap=cp.Snapshot(sales=state,sales_rows=[(T0,row)],all_slots=slots,now_ms=T0)
    history,_=cp.render(cp.parse("cpm:cust-time:"+ct.customer_ref(key)),snap,is_owner=True)
    assert "Exact booking" in history and "SCOPED_NOTE" in history and "Other account" not in history


def test_durable_owner_cockpit_scope_uses_channel_account_and_business(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from application.business_flows import customer_timeline as ct
    from application.organization.registry import OrganizationRegistry
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED","1")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED","1")
    tenant, actor = "tenant-test", "owner-test"
    sent=[]
    def send(**kwargs):
        sent.append(kwargs)
        return {"ok":True,"router_evidence":{"source":"telegram","message_id":len(sent)}}
    with SqliteEventStore(str(tmp_path/"actual.sqlite")) as store:
        org=OrganizationRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
        for business in ("one","two"):
            org.create(tenant_id=tenant,business_id=business,organization_id=business,name=business,idempotency_key=business)
            store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"root","payload":{"business_id":business,"target_user_id":actor,"role":"owner","enabled":True}})
        for business,lid,channel,account,note in [("one","tg","telegram","25","TG_SCOPE"),("one","vk1","vk","900","VK_SCOPE"),("one","vk2","vk","901","VK_OTHER_ACCOUNT"),("two","vk3","vk","900","OTHER_BUSINESS")]:
            store.append_event({"tenant_id":tenant,"event_type":"sales_pipeline@v1","user_id":"77","timestamp_ms":T0,"payload":{"business_id":business,"step":"lead_inbound","lead_id":lid,"name":lid,"source":channel,"customer_id":"77","conversation_ref":"77","provider_account_id":account,"note":note}})
        def screen(business,arg):
            env=SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex,correlation_id=uuid4().hex))
            result=handle_business_ops_summary({"tenant_id":tenant,"business_id":business,"user_id":actor,"op":"cockpit","arg":arg},SimpleNamespace(send_message=send),env,event_store=store,now_ms=T0+1000)
            assert result["ok"]
            return sent[-1]["text"], sent[-1].get("reply_markup")
        _,markup=screen("one","cpm:customers")
        callbacks=[b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        key=ct.customer_ref("vk:900:77")
        assert "cpm:customer:"+key in callbacks and "cpm:customer:77" in callbacks
        history,_=screen("one","cpm:cust-time:"+key)
        assert "VK_SCOPE" in history and all(note not in history for note in ("TG_SCOPE","VK_OTHER_ACCOUNT","OTHER_BUSINESS"))
        second,_=screen("two","cpm:cust-time:"+key)
        assert "OTHER_BUSINESS" in second and "VK_SCOPE" not in second


def test_customer_next_action_cannot_select_another_messengers_lead():
    from application.business_flows import customer_timeline as ct
    from application.business_flows import growth_cockpit as gc

    facts=[{"step":"lead_inbound","lead_id":"tg","name":"Telegram","source":"telegram","customer_id":"77"},
           {"step":"lead_inbound","lead_id":"vk","name":"VK","source":"vk","customer_id":"77","provider_account_id":"900","conversation_ref":"77"},
           {"step":"lead_next","lead_id":"vk","text":"only VK action","due_ms":T0}]
    state=sl.replay(facts); snap=cp.Snapshot(sales=state,now_ms=T0+1000)
    assert gc.customer_action(snap,"77") is None
    action=gc.customer_action(snap,ct.lead_customer_key(state.leads["vk"]))
    assert action is not None and action.cmd=="cpm:sales-lead:vk" and "only VK action" in action.reason
