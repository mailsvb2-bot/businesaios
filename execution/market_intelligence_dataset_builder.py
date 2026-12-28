from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from contracts.platforms.market_intelligence_contract import market_mapping as _safe_dict
from contracts.platforms.market_intelligence_provider_catalog import public_market_profile
from execution.market_intelligence_models import MarketIntelligenceDatasetRow

CANON_MARKET_INTELLIGENCE_DATASET_BUILDER = True


@dataclass(frozen=True)
class MarketIntelligenceDatasetBuilder:
    def build_rows(self, payload: Mapping[str, Any]) -> tuple[MarketIntelligenceDatasetRow, ...]:
        normalized = _safe_dict(payload)
        rows: list[MarketIntelligenceDatasetRow] = []
        for item in normalized.get('records') or []:
            record = _safe_dict(item)
            text = ' | '.join(
                token for token in [
                    str(record.get('title') or '').strip(),
                    str(record.get('body') or '').strip(),
                    str(record.get('url') or '').strip(),
                ]
                if token
            )
            rows.append(
                MarketIntelligenceDatasetRow(
                    source_family=str(normalized.get('source_family') or '').strip(),
                    provider=str(normalized.get('provider') or '').strip(),
                    record_id=str(record.get('external_id') or '').strip() or f"row:{len(rows)}",
                    text=text,
                    features={
                        'price': record.get('price'),
                        'rating': record.get('rating'),
                        'tags': list(record.get('tags') or []),
                        **({public_market_profile(record.get('provider'))['evidence_kind']: _safe_dict(record.get('evidence'))}
                           if public_market_profile(record.get('provider')) else {}),
                    },
                )
            )
        return tuple(rows)


__all__ = ['CANON_MARKET_INTELLIGENCE_DATASET_BUILDER', 'MarketIntelligenceDatasetBuilder']
