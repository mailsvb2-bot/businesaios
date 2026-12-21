from application.business_flows import sales as sl


def test_channel_change_without_subject_does_not_inherit_other_channel_id():
    first = {"step": "lead_inbound", "lead_id": "lead_1", "name": "A",
             "source": "telegram", "customer_id": "42"}
    next_fact = {"step": "lead_inbound", "lead_id": "lead_1", "name": "A", "source": "vk"}
    lead = sl.replay([first, next_fact]).leads["lead_1"]
    assert lead.source == "vk"
    assert lead.customer_id == ""
