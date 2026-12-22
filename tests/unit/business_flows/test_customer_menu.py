"""Customer navigation is tested through the actual DecisionCore booking owner.

The unconnected donor cpi implementation was never emitted by any provider.
Keep its paging, stale-selection and identity protections on the live bk route.
"""
from functools import partial

from application.business_flows import bookings as bk
from core.policies.telegram.routes.business_flow_routes import booking_callback
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from core.ux.unified_messenger_menu import customer_booking_menu
from runtime.handler_impl.domains.business_flow_ops import handle_bookings
from runtime.messaging.inbound_message import InboundMessage
from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
from tests.unit.telegram_p1a._support import make_ctx

NOW = 1_800_000_000_000


def test_menu_actions_go_to_one_booking_owner():
    ctx = make_ctx(cmd="", text="", args="", product={"product_id": "organization_platform"})
    rows = customer_booking_menu()["inline_keyboard"]
    for row, operation in zip(rows, ("list", "mine", "programs_list", "home"), strict=True):
        act = booking_callback(ctx, "42", row[0]["callback_data"], {}, {})
        assert act.action == "bookings@v1" and act.payload["op"] == operation
    for invalid in ("cpi:book:s1", "cpi:programs:0", "bk:book:s1", "bk:list:-1", "привет", ""):
        assert booking_callback(ctx, "42", invalid, {}, {}) is None


def _visit(flow, command, *, business="b1", user="77", account="900"):
    msg = InboundMessage(tenant_id="t1", user_id=user, channel="vk", text=command,
        transport_message_id="m", metadata={"chat_id": user},
        verified_business_id=business, verified_provider_account_id=account)
    act = UnifiedTelegramPolicyV3().propose(map_inbound_to_world_state(msg))
    assert act.action == "bookings@v1"
    result = handle_bookings({"tenant_id": "t1", **act.payload}, flow.effects, flow.env,
                             event_store=flow.store, now_ms=NOW)
    return result, flow.effects.sent[-1] if result.get("ok") else None


def _buttons(message):
    return [b["callback_data"] for row in message["reply_markup"]["inline_keyboard"] for b in row]


def test_customer_pages_and_booking_use_current_slots(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    _open_business(flow, "b1")
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for day in range(20, 28):
        run(op="add_slot", arg=f"2027-01-{day} 15:00 60 Consultation {day}", business_id="b1")
    _, first = _visit(flow, "bk:list:0")
    assert "Страница 1/2" in first["text"] and "bk:list:1" in _buttons(first)
    assert sum(x.startswith("bk:book:") for x in _buttons(first)) == 6
    _, last = _visit(flow, "bk:list:1")
    assert "Страница 2/2" in last["text"] and "bk:list:0" in _buttons(last)
    assert sum(x.startswith("bk:book:") for x in _buttons(last)) == 2
    _, stale = _visit(flow, "bk:list:5")
    assert "устарела" in stale["text"] and "bk:list:0" in _buttons(stale)
    choice = next(x for x in _buttons(last) if x.startswith("bk:book:"))
    _, booked = _visit(flow, choice)
    assert "Вы записаны" in booked["text"]
    _, replayed = _visit(flow, choice)
    assert "устарела" in replayed["text"]
    facts = [e["payload"] for e in flow.store.events if e["event_type"] == "bookings@v1"]
    assert sum(x.get("step") == "booked" for x in facts) == 1
    assert sum(x.customer_id == "vk:900:77" for x in bk.replay(facts).values()) == 1


def test_customer_button_rejects_foreign_identity_and_missing_verified_scope(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    for business in ("b1", "b2"):
        _open_business(flow, business)
        flow.run(partial(handle_bookings, now_ms=NOW), op="add_slot",
                 arg="2027-01-21 15:00 60 Consultation", business_id=business)
    _, listing = _visit(flow, "bk:list:0")
    choice = next(x for x in _buttons(listing) if x.startswith("bk:book:"))
    for scope in ({"business": "b2"}, {"user": "78"}, {"account": "901"}):
        _, stale = _visit(flow, choice, **scope)
        assert "устарела" in stale["text"]
    blocked, _ = _visit(flow, choice, account="")
    assert not blocked["ok"]
    assert not any(e["payload"].get("step") == "booked" for e in flow.store.events)



def test_customer_program_traversal_and_self_confirmation_use_one_registry(tmp_path, monkeypatch):
    """Owner enrolment -> native Telegram/VK/MAX client -> accepted lesson -> one completion -> owner readback.

    All transport effects and paid authority are synthetic; no customer/payment is contacted.
    """
    from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
    from crm.customer_registry import CustomerRegistry
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from security.secret_vault import InMemorySecretVault
    from tests.unit.p5.test_p5_5_business_role_bindings import ENV, Effects, _store

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", "1")
    store, claims = _store("b1", "b2"), InMemoryIdempotencyStore()
    customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=InMemorySecretVault())
    customer = customers.ensure_customer_identity(tenant_id="t", business_id="b1", channel="telegram", external_subject="77").customer.customer_id
    for channel, subject in (("vk", "88"), ("max", "99")):
        customers.attach_identity(tenant_id="t", business_id="b1", channel=channel, external_subject=subject, customer_id=customer)
    other = customers.ensure_customer_identity(tenant_id="t", business_id="b1", channel="vk", external_subject="100").customer.customer_id
    programs = ProgramPublicationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
    scope = dict(tenant_id="t", business_id="b1")
    program = programs.publish(**scope, actor_id="owner", title="Курс для клиента", idempotency_key="customer-course",
                               lessons=[{"title": "Урок первый", "content_kind": "link", "content_ref": "https://example.test/private-lesson"},
                                        {"title": "Урок второй", "content_kind": "text", "content_ref": "private material"}])
    enrollment = programs.enroll_customer(**scope, actor_id="owner", program_id=program["id"], customer_id=customer)
    programs.enroll_customer(**scope, actor_id="owner", program_id=program["id"], customer_id=other)
    evidence_scope = dict(**scope, program_id=program["id"], enrollment_id=enrollment["id"])
    programs.record_provider_acceptance(**evidence_scope, lesson_position=1, provider_key="telegram_bot", approval_id="approved-free",
                                        decision_id="delivery-created", provider_message_id="provider-1", history_id="history-1", recorded_at_ms=1_700_000_000_000)
    path = str(tmp_path / "organization-idempotency.jsonl")
    fx = Effects()

    def visit(text, *, channel="vk", user="88", business="b1", account="900"):
        msg = InboundMessage(tenant_id="t", user_id=user, channel=channel, text=text,
                             transport_message_id="synthetic", metadata={"chat_id": user}, verified_business_id=business,
                             verified_provider_account_id=account)
        act = UnifiedTelegramPolicyV3().propose(map_inbound_to_world_state(msg))
        assert act.action == "bookings@v1"
        out = handle_bookings({"tenant_id":"t", **act.payload}, fx, ENV, event_store=store, now_ms=NOW,
                              organization_idempotency_path=path)
        return out, fx.sent[-1] if out.get("ok") else None

    _, listing = visit("/my_programs", channel="telegram", user="77")
    assert "Курс для клиента — 0/2" in listing["text"]
    detail = next(x for x in _buttons(listing) if x.startswith("bk:program:"))
    _, page = visit(detail)
    assert "Урок первый" in page["text"] and "площадка приняла отправку" in page["text"]
    assert "ожидает отправки" in page["text"] and "private-lesson" not in page["text"] and "private material" not in page["text"]
    assert page["track_payload"]["_provider_native"]["provider_account_id"] == "900"
    done = next(x for x in _buttons(page) if x.startswith("bk:done:"))
    assert len(done.encode()) <= 64 and done.split(":")[-2] == "1"
    for wrong in ({"user":"100"}, {"business":"b2"}, {"user":"123"}):
        _, blocked = visit(done, **wrong)
        assert "недоступна" in blocked["text"]
    assert not programs.list_lesson_completions(**evidence_scope)
    # A forged pending lesson or stale page must not record a completion.
    _, blocked = visit(done.replace(":1:0", ":2:0"))
    assert "недоступна" in blocked["text"]
    _, blocked = visit(done[:-1] + "5")
    assert "недоступна" in blocked["text"]
    assert not programs.list_lesson_completions(**evidence_scope)
    _, completed = visit(done, channel="max", user="99", account="901")
    assert "Подтверждение учтено" in completed["text"] and "Пройдено: 1/2" in completed["text"]
    assert "Следующий материал (урок 2) ожидает подготовки владельцем" in completed["text"]
    assert "Отправка пока не подтверждена" in completed["text"]
    assert completed["channel"] == "max"
    _, again = visit(done)
    assert "Пройдено: 1/2" in again["text"]
    row, = programs.list_lesson_completions(**evidence_scope)
    assert row["completion_source"] == "customer_confirmed" and row["attested_by"] == customer
    assert programs.lesson_completion_summary(**scope)["lessons_completed"] == 1
    assert not any(x.startswith("bk:done:") for x in _buttons(again))
    monkeypatch.setenv("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", "0")
    _, disabled = visit(done)
    assert "недоступно" in disabled["text"]
    assert len(programs.list_lesson_completions(**evidence_scope)) == 1
    # The next lesson is not magically sent; only a new provider acceptance
    # may permit its own completion and final program status.
    monkeypatch.setenv("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", "1")
    programs.record_provider_acceptance(**evidence_scope, lesson_position=2, provider_key="telegram_bot", approval_id="approved-free-2",
                                        decision_id="delivery-created-2", provider_message_id="provider-2", history_id="history-2", recorded_at_ms=1_700_000_000_001)
    _, final = visit(done.replace(":1:0", ":2:0"))
    assert "Программа завершена" in final["text"] and "Пройдено: 2/2" in final["text"]
    assert len(programs.list_lesson_completions(**evidence_scope)) == 2


def test_program_continuation_does_not_infer_completion_or_skip_earlier_lesson():
    from application.commerce.phase18_program_publication_registry import lesson_continuation
    assert lesson_continuation([1, 2, 3], {1, 3}, {3}) == {"state": "awaiting_completion", "lesson_position": 1}
    assert lesson_continuation([1, 2, 3], {1, 3}, {1, 3}) == {"state": "requires_owner_review", "lesson_position": 2}
    assert lesson_continuation([1, 2], {1}, {2}) == {"state": "evidence_refresh_required", "lesson_position": None}
    assert lesson_continuation([1], {2}, set()) == {"state": "evidence_refresh_required", "lesson_position": None}
