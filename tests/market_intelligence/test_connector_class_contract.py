"""Public import, dataclass constructor and metadata remain stable after catalog consolidation."""
import dataclasses
import hashlib
import importlib
import inspect
import json

from connectors.platform.market_intelligence.registry_bundle import market_intelligence_connector_catalog
from contracts.platforms.market_intelligence_provider_catalog import (
    FAMILY_OPERATIONS,
    MARKET_INTELLIGENCE_ACTION_TO_FAMILY,
)
from execution.effectors import market_intelligence as effectors


def _class_row(cls):
    fields = [(field.name, str(field.type), None if field.default is dataclasses.MISSING else field.default,
               None if field.default_factory is dataclasses.MISSING else
               field.default_factory.__module__ + "." + field.default_factory.__qualname__)
              for field in dataclasses.fields(cls)]
    assert importlib.import_module(cls.__module__).__dict__[cls.__name__] is cls
    assert cls.__name__ in importlib.import_module(cls.__module__).__all__
    return [cls.__module__, cls.__name__, [parent.__module__ + "." + parent.__name__ for parent in cls.__mro__],
            str(inspect.signature(cls)), fields]


def _snapshot():
    classes = list(market_intelligence_connector_catalog().values())
    families = sorted({cls.__bases__[0] for cls in classes}, key=lambda cls: cls.__module__)
    actions = [getattr(effectors, name) for name in sorted(effectors.__all__)]
    assert len(classes) == 49 and len(families) == len(actions) == 12
    ted = market_intelligence_connector_catalog()["ted_public_procurement"]
    assert ted.__module__ == ted.__bases__[0].__module__ == "interfaces.market_intelligence.content_platform_family"
    assert hashlib.sha256(json.dumps([_class_row(ted)], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest() == "84dec7befb906dbf29b4fc6c175c7e0751158c952b92addefb9a104f40dfa1f4"
    assert ted()._operation_names() == ("sync_publications",)
    return [_class_row(cls) for cls in [*(cls for cls in classes if cls is not ted), *families, *actions]]


def test_catalog_class_contract_preserved():
    fingerprint = hashlib.sha256(json.dumps(_snapshot(), ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    assert fingerprint == "60c9d6cf8e4ede2381a5680413c8bcf31bcb72e259b7ea5ee166d041f7fc7f7a"


def test_all_declared_effectors_use_existing_family_operations_and_fresh_connectors():
    for name in effectors.__all__:
        cls = getattr(effectors, name)
        first, second = cls(), cls()
        assert first.connector is not second.connector
        assert first.external_system == "market_intelligence"
        assert MARKET_INTELLIGENCE_ACTION_TO_FAMILY[first.action_type] == first.source_family == first.connector.source_family
        assert first.operation == FAMILY_OPERATIONS[first.source_family][0]
        result = first.execute({"payload":{"tenant_id":"test-tenant", "query":"synthetic", "dry_run":True}})
        assert result.executed and not result.verified and result.code == "dry_run"
