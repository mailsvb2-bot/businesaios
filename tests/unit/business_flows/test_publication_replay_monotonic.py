from application.business_flows.publications import draft, replay


def test_manual_publication_is_monotonic_against_stale_schedule_events():
    change = draft({}, "telegram Title | Body", now_ms=1)
    pid = change["pub_id"]
    events = [
        change,
        {"step": "pub_published", "pub_id": pid, "at_ms": 2},
        {"step": "pub_scheduled", "pub_id": pid, "at_ms": 3},
        {"step": "pub_unscheduled", "pub_id": pid, "at_ms": 4},
        {"step": "pub_published", "pub_id": pid, "at_ms": 5},
    ]
    publication = replay(events)[pid]
    assert (publication.status, publication.published_ms) == ("published", 2)
