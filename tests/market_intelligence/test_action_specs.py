from execution.market_intelligence_action_specs import build_market_intelligence_action_specs


def test_market_intelligence_action_specs_cover_all_families() -> None:
    specs = build_market_intelligence_action_specs()
    assert len(specs) == 12
    assert 'sync_marketplace_catalog' in specs
    assert 'sync_newsletter_intelligence' in specs


def test_catalog_policy_registration_and_route_agree_on_read_only_actions() -> None:
    from contracts.platforms.market_intelligence_provider_catalog import (
        FAMILY_OPERATIONS,
        MARKET_INTELLIGENCE_ACTION_TO_FAMILY,
        PROVIDER_FAMILY_MAP,
    )
    from execution.market_intelligence_effector_catalog import (
        MARKET_INTELLIGENCE_ACTION_TYPES,
        build_market_intelligence_effector,
    )
    from execution.market_intelligence_models import MarketIntelligenceIngestionRequest
    from execution.market_intelligence_policy import MarketIntelligencePolicy
    from execution.market_intelligence_provider_matrix import MarketIntelligenceProviderMatrix
    from interfaces.market_intelligence.registry import CONNECTORS

    specs = build_market_intelligence_action_specs()
    assert tuple(specs) == tuple(MARKET_INTELLIGENCE_ACTION_TYPES) == tuple(MARKET_INTELLIGENCE_ACTION_TO_FAMILY)
    assert set(MARKET_INTELLIGENCE_ACTION_TO_FAMILY.values()) == set(FAMILY_OPERATIONS)
    for action, family in MARKET_INTELLIGENCE_ACTION_TO_FAMILY.items():
        spec = specs[action]
        assert spec.action_type == action and spec.action_class == 'market_intelligence_read'
        assert spec.externally_verified and spec.idempotent and spec.bounded_by_blast_radius and not spec.prod_ready
        effector = build_market_intelligence_effector(action_type=action)
        assert effector.source_family == family and effector.operation == FAMILY_OPERATIONS[family][0]
        for provider, provider_family in PROVIDER_FAMILY_MAP.items():
            if provider_family == family:
                request = MarketIntelligenceIngestionRequest(tenant_id='isolated', provider=provider, source_family=family, action_type=action, query='public', limit=1)
                assert MarketIntelligencePolicy().validate_request(request) is request
                assert action in CONNECTORS[provider]['action_types']
    assert MarketIntelligenceProviderMatrix().action_to_family == MARKET_INTELLIGENCE_ACTION_TO_FAMILY
