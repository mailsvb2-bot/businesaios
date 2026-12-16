"""P1-21: follow-ups dispatch only for a scoped, verified provider identity."""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial

from application.business_flows import sales as sl
from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline

NOON = int(datetime(2027, 3, 1, 9, 0, tzinfo=UTC).timestamp() * 1000)  # 12:00 MSK
H = 3_600_000


def _planned(flow, *, business_id=None, customer_id="cust1", account_id=None, chat_id=None, path=None):
    kwargs = {"business_id": business_id} if business_id else {}
    def handler(at):
        return partial(handle_sales_pipeline, now_ms=at, lead_idempotency_path=path)
    sales = partial(flow.run, handler(NOON), **kwargs)
    sales(op="inbound", arg="Привет", reply="ok", user_id=customer_id,
          **({"channel": "telegram"} if account_id else {}),
          **({"provider_account_id": account_id} if account_id else {}),
          **({"chat_id": chat_id} if chat_id else {}))
    sales(op="followup_plan", arg="1 | 1 | Напоминаю о записи")
    return partial(flow.run, handler(NOON + 2 * H), **kwargs)


def _track(flow):
    def track_event(**kw):
        payload = dict(kw["payload"])
        flow.store.events.append({"tenant_id": payload["tenant_id"], "user_id": payload["user_id"],
                                  "event_type": kw["event_type"], "timestamp_ms": len(flow.store.events),
                                  "payload": payload})
        return {"ok": True}
    flow.effects.track_event = track_event


def _provider_send(flow, *, ok=True):
    from runtime._internal.effects_actions.telegram.messaging_parts.message_factory import build_outbound_message
    def send(**kw):
        flow.effects.sent.append(kw)
        if not kw.get("business_id") or not isinstance(kw.get("track_payload"), dict):
            return {"ok": True, "router_evidence": {"source": "telegram", "message_id": len(flow.effects.sent)}}
        msg = build_outbound_message(
            decision_id=kw["decision_id"], correlation_id=kw["correlation_id"],
            tenant_id=kw["tenant_id"], business_id=kw["business_id"], user_id=kw["user_id"],
            text=kw["text"], reply_markup=kw.get("reply_markup"), callback_query_id=kw.get("callback_query_id"),
            track_event_type=None, track_payload=kw["track_payload"], channel=kw["channel"],
            priority="normal", critical=True,
        )
        meta = {"delivery_key": msg.delivery_key, "external_id": "provider-message-1",
                "delivery_finalized": bool(ok), "provider_status": "live_executed" if ok else "rejected"}
        return {"ok": ok, "meta": meta}
    flow.effects.send_message = send


def _state(flow):
    return next(iter(sl.replay([e["payload"] for e in flow.store.events]).leads.values()))


def test_legacy_unscoped_followup_never_reuses_customer_id_as_provider_recipient(flow, monkeypatch):
    monkeypatch.delenv("BAI_SALES_FOLLOWUP_CONFIRMED_DELIVERY", raising=False)
    later = _planned(flow)
    before = len(flow.effects.sent)
    later(op="followup_dispatch")
    assert not [m for m in flow.effects.sent[before:] if m["text"] == "Напоминаю о записи"]
    assert _state(flow).followup_id


def test_scoped_verified_identity_settles_only_after_provider_finalization(flow, tmp_path):
    _track(flow)
    later = _planned(flow, business_id="b1", customer_id="123456", account_id="77", chat_id="123456",
                     path=str(tmp_path / "followup-idempotency.jsonl"))
    _provider_send(flow)
    _, text = later(op="followup_dispatch")
    lead = _state(flow)
    assert "Подтверждено провайдером: 1" in text
    assert not lead.followup_id and not lead.followup_pending_id
    assert any(e["payload"].get("step") == "followup_settled" and
               e["payload"].get("delivery_ref") == "provider-message-1" for e in flow.store.events)


def test_uncertain_provider_delivery_is_reserved_and_never_blindly_retried(flow, tmp_path):
    _track(flow)
    later = _planned(flow, business_id="b1", customer_id="123456", account_id="77", chat_id="123456",
                     path=str(tmp_path / "followup-idempotency.jsonl"))
    _provider_send(flow, ok=False)
    _, text = later(op="followup_dispatch")
    assert "требуют сверки: 1" in text
    lead = _state(flow)
    assert lead.followup_pending_id and lead.followup_id == lead.followup_pending_id
    sends = len([m for m in flow.effects.sent if m["text"] == "Напоминаю о записи"])
    later(op="followup_dispatch")
    assert len([m for m in flow.effects.sent if m["text"] == "Напоминаю о записи"]) == sends == 1
    assert _state(flow).followup_pending_id


def test_quiet_hours_and_optout_still_apply(flow):
    later = _planned(flow, business_id="b1", customer_id="123456", account_id="77", chat_id="123456")
    night = int(datetime(2027, 3, 1, 20, 0, tzinfo=UTC).timestamp() * 1000)  # 23:00 MSK
    assert "тихие часы" in flow.run(partial(handle_sales_pipeline, now_ms=night), business_id="b1",
                                    op="followup_dispatch")[1]
    flow.run(partial(handle_sales_pipeline, now_ms=NOON), business_id="b1", op="optout", arg="1 | подтвердить")
    assert "Подтверждено провайдером: 0" in later(op="followup_dispatch")[1]
    assert not _state(flow).followup_id
