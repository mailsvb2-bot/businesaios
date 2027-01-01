from __future__ import annotations

from functools import partial

from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary, handle_sales_pipeline

NOW = 1_800_000_000_000


def _screen(flow, data):
    flow.run(partial(handle_business_ops_summary, now_ms=NOW), op="cockpit", arg=data)
    msg = flow.effects.sent[-1]
    cbs = [b["callback_data"] for row in (msg.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
    return msg["text"], cbs


def test_sales_screens_and_stage_buttons_reuse_reducer(flow) -> None:
    flow.run(partial(handle_sales_pipeline, now_ms=NOW), op="add", arg="Анна | Instagram")
    text, cbs = _screen(flow, "cpm:sales")
    assert "Анна · новый" in text and "cpm:sales-recent" in cbs
    lead = next(c for c in cbs if c.startswith("cpm:sales-lead:"))
    assert all(len(c.encode()) <= 64 for c in cbs)
    text, cbs = _screen(flow, lead)
    lead_id = lead.split(":")[2]
    assert f"cpm:sales-ev:{lead_id}:contact" in cbs and cbs[-2:] == ["cpm:sales", "cpm:menu"]
    text, cbs = _screen(flow, f"cpm:sales-ev:{lead_id}:contact")
    assert "Анна: на связи" in text and f"cpm:sales-ev:{lead_id}:need" in cbs
    text, _ = _screen(flow, f"cpm:sales-ev:{lead_id}:checkout")  # skip refused by the shared reducer
    assert "Не получилось" in text
    _screen(flow, f"cpm:sales-ev:{lead_id}:handoff")
    text, cbs = _screen(flow, "cpm:sales")
    assert "cpm:sales-handoffs" in cbs
    text, cbs = _screen(flow, "cpm:sales-handoffs")
    assert "1. Анна" in text and f"cpm:sales-ev:{lead_id}:resume" in cbs
    _screen(flow, f"cpm:sales-ev:{lead_id}:paid")
    text, _ = _screen(flow, "cpm:sales-recent")
    assert "Анна · купил" in text
    text, _ = _screen(flow, f"cpm:sales-actions:{lead_id}")
    assert "закрыто" in text
    assert "неактуальна" in _screen(flow, "cpm:sales-lead:lead_nope")[0]


def test_all_native_sales_pages_keep_exact_lead_and_handoff_actions(flow):
    from application.business_flows import cockpit as cp
    from application.business_flows import sales

    run = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOW))
    for index in range(10):
        run(op="add",arg=f"Open {index} | telegram")
        run(op="event",arg=f"{sales.add_lead(f'Open {index} | telegram')['lead_id']} handoff")
    for index in range(9):
        name=f"Closed {index} | telegram"
        run(op="add",arg=name)
        lid=sales.add_lead(name)["lead_id"]
        run(op="event",arg=f"{lid} handoff")
        run(op="event",arg=f"{lid} paid")
    expected = {sales.add_lead(f"Open {i} | telegram")["lead_id"] for i in range(10)}
    def walk(root,page_count):
        result=[]
        callback=root
        for n in range(page_count):
            text, buttons = _screen(flow,callback)
            assert f"Страница {n+1}/{page_count}" in text
            result += [c.rsplit(":",1)[1] for c in buttons if c.startswith("cpm:sales-lead:")]
            assert all(len(c.encode()) <= 64 for c in buttons)
            if n+1<page_count:
                callback=f"{root}:{n+1}"
                assert callback in buttons and cp.parse(callback).action==root.split(":")[1]
        assert len(result)==len(set(result))
        return result
    assert set(walk("cpm:sales",2))==expected
    assert set(walk("cpm:sales-handoffs",3))==expected
    expected_closed=[sales.add_lead(f"Closed {i} | telegram")["lead_id"] for i in reversed(range(9))]
    assert walk("cpm:sales-recent",2)==expected_closed
    _, buttons = _screen(flow,"cpm:sales-handoffs:2")
    chosen = next(c for c in buttons if c.startswith("cpm:sales-ev:"))
    chosen_id=chosen.split(":")[2]
    _screen(flow,chosen)
    assert chosen_id not in walk("cpm:sales-handoffs",3)
    assert chosen_id in walk("cpm:sales",2)
    assert "неактуальна" in _screen(flow,"cpm:sales:99")[0]
    assert "неактуальна" in _screen(flow,"cpm:sales:1:extra")[0]
