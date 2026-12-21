import pytest
from application.business_flows import sales_inbound as si


def test_replayed_event_cannot_change_recipient():
    kw = dict(channel="vk", subject="42", name="A", source_ref="community1",
              event_id="evt1", text="hello", ai_allowed=False)
    fact = si.record_message([], **kw)
    assert si.record_message([fact], **kw) is None
    with pytest.raises(ValueError, match="identity_conflict"):
        si.record_message([fact], **{**kw, "subject": "43"})
