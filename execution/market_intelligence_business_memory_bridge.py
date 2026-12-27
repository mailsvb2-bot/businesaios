from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from contracts.platforms.market_intelligence_contract import market_mapping as _safe_dict
from contracts.platforms.market_intelligence_provider_catalog import public_market_profile
from execution.market_intelligence_derived_evidence_governance import MarketIntelligenceDerivedEvidenceGovernance
from execution.market_intelligence_memory_discipline import MarketIntelligenceMemoryDiscipline

CANON_MARKET_INTELLIGENCE_BUSINESS_MEMORY_BRIDGE = True


@dataclass
class MarketIntelligenceBusinessMemoryBridge:
    governance: MarketIntelligenceDerivedEvidenceGovernance = field(default_factory=MarketIntelligenceDerivedEvidenceGovernance)
    discipline: MarketIntelligenceMemoryDiscipline = field(default_factory=MarketIntelligenceMemoryDiscipline)

    def to_memory_payload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        normalized = _safe_dict(payload)
        if public_market_profile(normalized.get('provider')) and normalized.get('business_id') not in (None, '', 'unknown'):
            return self._public_observation(normalized)
        records = [dict(row) for row in list(normalized.get('records') or [])[:25]]
        compacted = self.discipline.compact(signals=records)
        promoted: list[dict[str, Any]] = []
        for row in compacted:
            verdict = self.discipline.evaluate(signal=row, prior_signals=compacted)
            if verdict.should_promote:
                promoted.append(
                    {
                        'external_id': str(row.get('external_id') or '').strip(),
                        'title': str(row.get('title') or '').strip(),
                        'url': row.get('url'),
                        'price': row.get('price'),
                        'rating': row.get('rating'),
                        'freshness_score': verdict.freshness_score,
                        'retention_until': verdict.retention_until,
                    }
                )
        out: dict[str, Any] = {
            'memory_kind': 'market_intelligence',
            'memory_policy_controlled': True,
            'source_family': str(normalized.get('source_family') or '').strip(),
            'provider': str(normalized.get('provider') or '').strip(),
            'summary': _safe_dict(normalized.get('summary')),
            'records_count': len(records),
            'promoted_signals': promoted,
        }
        if promoted:
            derived = self.governance.build(
                tenant_id=str(normalized.get('tenant_id') or 'default'),
                business_id=str(normalized.get('business_id') or 'unknown'),
                derived_kind='market_signal_summary',
                confidence=0.80,
                raw_records=records,
                payload={
                    'source_family': str(normalized.get('source_family') or '').strip(),
                    'provider': str(normalized.get('provider') or '').strip(),
                    'records_count': len(records),
                    'promoted_signals': promoted,
                },
                ranking_policy_name='market_intelligence_memory_promotion_v2',
                explainability={'promoted_count': len(promoted), 'compacted_count': len(compacted), 'memory_policy': 'time_aware_memory_discipline_v1'},
            )
            out['derived_evidence'] = derived.as_dict()
        else:
            out['derived_evidence'] = None
            out['memory_note'] = 'no signals promoted by policy'
        return out

    def _public_observation(self, normalized: Mapping[str, Any]) -> dict[str, Any]:
        """Retain the actual bounded provider receipt, not a buyer or demand prediction."""
        profile = public_market_profile(normalized['provider'])
        summary = {k: v for k, v in _safe_dict(normalized.get('summary')).items() if k != 'observation_replayed'}
        moment, query, observation_id = summary.get('observed_at'), normalized.get('query'), normalized.get('observation_id')
        if not moment or not query or not isinstance(observation_id, str) or not observation_id or summary.get('evidence_kind') != profile['evidence_kind']:
            raise ValueError('public_repository_observation_receipt_missing')
        # Durable provider replay decodes JSON objects in a different insertion order.
        records = json.loads(json.dumps(normalized.get('records', []), sort_keys=True, ensure_ascii=False))
        collection = 'repositories' if normalized['provider'] == 'github_open_products' else 'notices'
        repositories = [{k: row[k] for k in ('external_id', 'title', 'url', 'evidence')} for row in records]
        receipt = dict(provider=normalized['provider'], source_family=normalized['source_family'],
                       external_id=f"observation:{query}:{moment}", observation_id=observation_id, observed_at=moment, summary=summary, **{collection: repositories})
        derived = self.governance.build(tenant_id=normalized['tenant_id'], business_id=normalized['business_id'],
            derived_kind=profile['derived_kind'], confidence=1.0, raw_records=json.loads(json.dumps([receipt, *records], sort_keys=True, ensure_ascii=False)),
            payload={'query': query, 'summary': summary, collection: repositories, 'observation_id': observation_id},
            ranking_policy_name=profile['derived_kind'] + '_receipt_v1',
            explainability={'purpose': 'developer activity observation only; no demand or buyer inference' if collection == 'repositories' else profile['interpretation']})
        return {'memory_kind': 'market_intelligence', 'memory_policy_controlled': True, 'provider': normalized['provider'],
                'source_family': normalized['source_family'], 'summary': summary, 'records_count': len(records),
                'promoted_signals': [], 'derived_evidence': derived.as_dict()}


__all__ = ['CANON_MARKET_INTELLIGENCE_BUSINESS_MEMORY_BRIDGE', 'MarketIntelligenceBusinessMemoryBridge']
