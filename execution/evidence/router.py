from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from crm.verification.crm_write_verifier import CrmWriteVerifier
from execution.evidence.base import EvidenceVerifier, _dictish, _tuple_refs
from execution.evidence.market_intelligence import MarketIntelligenceEvidenceVerifier
from execution.evidence.result import EvidenceResult

CANON_EVIDENCE_ROUTER = True
SEO_PUBLICATION_ACTIONS = ('create_landing_page', 'publish_service_page', 'publish_article')


@dataclass(frozen=True)
class AdsEvidenceVerifier(EvidenceVerifier):
    action_prefixes: tuple[str, ...] = ('ACTION_ADS_', 'ACTION_LAUNCH_', 'launch_campaign', 'update_budget')

    def verify(self, request, action, action_result, connector_result) -> EvidenceResult:
        return self._verify_from_payload(
            status='ads',
            request=request,
            action=action,
            action_result=action_result,
            connector_result=connector_result,
        )


@dataclass(frozen=True)
class CommunicationsEvidenceVerifier(EvidenceVerifier):
    action_prefixes: tuple[str, ...] = ('ACTION_COMM_', 'send_', 'message_')

    def verify(self, request, action, action_result, connector_result) -> EvidenceResult:
        return self._verify_from_payload(
            status='communications',
            request=request,
            action=action,
            action_result=action_result,
            connector_result=connector_result,
        )


@dataclass(frozen=True)
class CrmEvidenceVerifier(EvidenceVerifier):
    action_prefixes: tuple[str, ...] = ('ACTION_CRM_', 'route_lead', 'crm_')

    def verify(self, request, action, action_result, connector_result) -> EvidenceResult:
        return self._verify_from_payload(
            status='crm',
            request=request,
            action=action,
            action_result=action_result,
            connector_result=connector_result,
        )


@dataclass(frozen=True)
class PlatformsEvidenceVerifier(EvidenceVerifier):
    action_prefixes: tuple[str, ...] = ('ACTION_PLATFORM_', 'create_listing', 'reply_to_inquiry', 'request_review')

    def verify(self, request, action, action_result, connector_result) -> EvidenceResult:
        return self._verify_from_payload(
            status='platforms',
            request=request,
            action=action,
            action_result=action_result,
            connector_result=connector_result,
        )


@dataclass(frozen=True)
class SeoEvidenceVerifier(EvidenceVerifier):
    action_prefixes: tuple[str, ...] = ('ACTION_SEO_', *SEO_PUBLICATION_ACTIONS)

    def verify(self, request, action, action_result, connector_result) -> EvidenceResult:
        if action.action_type not in SEO_PUBLICATION_ACTIONS:
            return self._verify_from_payload(status='seo', request=request, action=action, action_result=action_result, connector_result=connector_result)
        connector = _dictish(connector_result)
        evidence = _dictish(connector.get('evidence'))
        check = _dictish(evidence.get('verify', connector.get('verify')))
        receipt = _dictish(check.get('payload', check))
        listed = receipt.get('external_refs')
        candidates = (receipt.get('external_ref'), *(listed if isinstance(listed, list | tuple) else ()))
        refs = _tuple_refs(*(ref for ref in candidates if isinstance(ref, str)))
        dry_run = any(source.get('dry_run') for source in (_dictish(getattr(action, 'payload', {})), connector, evidence))
        verified = bool(action_result.executed and check.get('ok') is True and refs and not dry_run)
        return EvidenceResult(verified, 'seo' if verified else 'unverified', float(verified), refs if verified else (),
                              code='verified' if verified else 'seo_readback_required',
                              message='publication verified' if verified else 'external publication not confirmed')


@dataclass(frozen=True)
class EvidenceRouter:
    verifiers: tuple[EvidenceVerifier, ...] = field(default_factory=tuple)

    def verify(self, *, request: Any, action: Any, action_result: Any, connector_result: Any | None = None) -> EvidenceResult:
        action_type = str(getattr(action, "action_type", "") or "")
        for verifier in self.verifiers:
            if not verifier.action_prefixes:
                continue
            if any(token and token in action_type for token in verifier.action_prefixes):
                return verifier.verify(request, action, action_result, connector_result)
        return PlatformsEvidenceVerifier().verify(request, action, action_result, connector_result)


def build_evidence_router() -> EvidenceRouter:
    return EvidenceRouter(
        verifiers=(
            AdsEvidenceVerifier(),
            PlatformsEvidenceVerifier(),
            SeoEvidenceVerifier(),
            CommunicationsEvidenceVerifier(),
            CrmEvidenceVerifier(),
            MarketIntelligenceEvidenceVerifier(),
        )
    )


__all__ = [
    'CANON_EVIDENCE_ROUTER',
    'EvidenceRouter',
    'build_evidence_router',
    'AdsEvidenceVerifier',
    'PlatformsEvidenceVerifier',
    'SeoEvidenceVerifier',
    'CommunicationsEvidenceVerifier',
    'CrmEvidenceVerifier',
    'CrmWriteVerifier',
    'MarketIntelligenceEvidenceVerifier',
]
