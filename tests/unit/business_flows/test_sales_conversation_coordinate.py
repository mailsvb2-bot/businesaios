from application.business_flows import sales as sl, sales_inbound as si


def test_conversation_reference_is_distinct_from_customer():
    fact = si.record_message([], channel="max", subject="42", name="A", source_ref="bot",
                             event_id="m1", text="hi", ai_allowed=False, conversation_ref="91")
    lead = sl.replay([fact]).leads[fact["lead_id"]]
    assert lead.customer_id == "42"
    assert lead.conversation_ref == "91"
    refreshed = {**fact, "source": "vk"}
    refreshed.pop("conversation_ref")
    assert not sl.replay([fact, refreshed]).leads[fact["lead_id"]].conversation_ref
