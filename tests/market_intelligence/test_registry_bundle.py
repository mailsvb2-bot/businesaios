from connectors.platform.market_intelligence.registry_bundle import build_market_intelligence_registry_entries


def test_market_intelligence_registry_bundle_has_all_connectors() -> None:
    entries = build_market_intelligence_registry_entries()
    assert len(entries) >= 47
    connector_ids = {entry.connector_id for entry in entries}
    assert 'amazon' in connector_ids
    assert 'facebook_ad_library' in connector_ids
    assert 'google_trends' in connector_ids
    assert 'mailchimp_public' in connector_ids


def test_catalog_preserves_all_48_provider_identities_and_factories():
    # Fingerprint captured from the pre-collapse registry's exact ordered
    # identities, version, rank, enabled flags, tags and concrete factory names.
    import hashlib
    import json

    from boot.market_intelligence_connectors_boot import load_market_intelligence_connector_catalog
    from connectors.platform.connector_registry import ConnectorRegistry
    from execution.market_intelligence_connector_resolver import MarketIntelligenceConnectorResolver

    boot = load_market_intelligence_connector_catalog()
    resolver = MarketIntelligenceConnectorResolver()
    entries = build_market_intelligence_registry_entries()
    assert len(entries) == len(boot) == len(resolver.factories) == 49
    assert list(boot) == list(resolver.factories) == [e.connector_id for e in entries]
    registry = ConnectorRegistry()
    registry.register_many(entries)
    rows = []
    for entry in entries:
        connector = resolver.build(entry.connector_id)
        assert type(connector) is boot[entry.connector_id] is type(entry.connector._connector)
        assert resolver.factories[entry.connector_id] is boot[entry.connector_id]
        assert registry.get(connector_id=entry.connector_id, provider=entry.provider, version=entry.version) is entry.connector
        rows.append((entry.connector_id, entry.provider, entry.version, entry.rank,
                     entry.enabled, list(entry.tags), type(connector).__name__))
    ted = [row for row in rows if row[0] == "ted_public_procurement"]
    assert ted == [("ted_public_procurement", "ted_public_procurement", "v1", 30, True, ["content_platform", "market_intelligence", "ted_public_procurement"], "TedPublicProcurementConnector")]
    assert hashlib.sha256(json.dumps([row for row in rows if row[0] != "ted_public_procurement"], separators=(",", ":")).encode()).hexdigest() == "cd51765241bd87e825478b253b2e5edafd2c05fcd83f1d0a14edccff3143a2d2"
