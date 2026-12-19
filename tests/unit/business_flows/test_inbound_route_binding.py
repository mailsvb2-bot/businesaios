from application.business_flows import sales as sl


def test_inbound_refresh_keeps_channel_and_subject_together():
    first = {"step": "lead_inbound", "lead_id": "lead_1", "name": "A",
             "source": "telegram", "customer_id": "123"}
    second = {**first, "source": "vk", "customer_id": "456"}
    lead = sl.replay([first, second]).leads["lead_1"]
    assert (lead.source, lead.customer_id) == ("vk", "456")
