from dataclasses import replace

import pytest

from contracts.artifact import Artifact
from contracts.asset import Asset
from contracts.business_constraints import BusinessConstraint
from contracts.business_resource import BusinessResource
from contracts.business_service import BusinessService
from contracts.campaign import Campaign
from contracts.customer import normalize_customer_optional_text, normalize_customer_subject
from contracts.deal import Deal
from contracts.document import Document
from contracts.employee import Employee
from contracts.lead import Lead
from contracts.opportunity import Opportunity
from contracts.organization import Organization
from contracts.partner import Partner
from contracts.person import Person
from contracts.task import WaitCondition, WaitConditionKind


@pytest.mark.parametrize(
    ("entity", "status_field", "kind", "status_label"),
    [
        (Artifact("a", "t", "b"), "status", "artifact", "artifact"),
        (Asset("a", "t", "b", "equipment"), "lifecycle_status", "asset", "asset"),
        (BusinessConstraint("c", "t", "b", "budget"), "lifecycle_status", "business constraint", "constraint"),
        (BusinessResource("r", "t", "b", "equipment"), "lifecycle_status", "business resource", "business resource"),
        (BusinessService("s", "t", "b"), "status", "business service", "business service"),
        (Campaign("c", "t", "b"), "lifecycle_status", "campaign", "campaign"),
        (Deal("d", "t", "b"), "lifecycle_status", "deal", "deal"),
        (Document("d", "t", "b", "a"), "status", "document", "document"),
        (Employee("e", "t", "b", "p", "o"), "status", "employee", "employee"),
        (Lead("l", "t", "b"), "lifecycle_status", "lead", "lead"),
        (Opportunity("o", "t", "b"), "lifecycle_status", "opportunity", "opportunity"),
        (Organization("o", "t", "b"), "status", "organization", "organization"),
        (Partner("p", "t", "b", "person", "p"), "status", "partner", "partner"),
        (Person("p", "t", "b"), "status", "person", "person"),
    ],
)
def test_archive_lifecycle_preserves_entity_specific_errors(entity, status_field, kind, status_label):
    active = replace(entity, created_at_ms="10", updated_at_ms="20")
    assert (active.created_at_ms, active.updated_at_ms, active.archived_at_ms) == (10, 20, None)
    archived = replace(active, **{status_field: "archived"}, archived_at_ms="15")
    assert archived.archived_at_ms == 15
    with pytest.raises(ValueError, match=f"^{kind} timestamps are invalid$"):
        replace(active, updated_at_ms=9)
    with pytest.raises(ValueError, match="^archived_at_ms must be >= created_at_ms$"):
        replace(active, **{status_field: "archived"}, archived_at_ms=9)
    with pytest.raises(ValueError, match=f"^archived {status_label} requires archived_at_ms$"):
        replace(active, **{status_field: "archived"})
    with pytest.raises(ValueError, match=f"^active {status_label} cannot have archived_at_ms$"):
        replace(active, archived_at_ms=15)
    with pytest.raises(ValueError, match="^invalid tenant_id$"):
        replace(active, tenant_id="t\x01")


@pytest.mark.parametrize(
    ("entity", "field", "limit"),
    [
        (Asset("a", "t", "b", "equipment"), "state_key", 120),
        (BusinessResource("r", "t", "b", "equipment"), "state_key", 160),
        (BusinessService("s", "t", "b"), "name", 300),
        (Campaign("c", "t", "b"), "channel_key", 120),
        (Campaign("c", "t", "b"), "objective_key", 120),
        (Deal("d", "t", "b"), "pipeline_key", 120),
        (Deal("d", "t", "b"), "stage_key", 120),
        (Opportunity("o", "t", "b"), "source_kind", 120),
        (Opportunity("o", "t", "b"), "stage_key", 120),
        (Organization("o", "t", "b"), "name", 300),
        (WaitCondition("w", WaitConditionKind.WEBHOOK, correlation_key="x"), "correlation_key", 500),
    ],
)
def test_optional_text_preserves_field_limits(entity, field, limit):
    assert getattr(replace(entity, **{field: "x" * limit}), field) == "x" * limit
    assert getattr(replace(entity, **{field: " a\x00\t b "}), field) == "a b"
    with pytest.raises(ValueError, match=f"^invalid {field}$"):
        replace(entity, **{field: "x" * (limit + 1)})


def test_customer_public_normalizers_keep_distinct_limits():
    assert normalize_customer_subject("telegram", "x" * 512) == ("telegram", "x" * 512)
    with pytest.raises(ValueError, match="^invalid external_subject$"):
        normalize_customer_subject("telegram", "x" * 513)
    assert normalize_customer_optional_text("  a\x00 b ", "name") == "a b"
    assert normalize_customer_optional_text("x" * 200, "name") == "x" * 200
    with pytest.raises(ValueError, match="^invalid name$"):
        normalize_customer_optional_text("x" * 201, "name")
