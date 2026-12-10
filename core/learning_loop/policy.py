from __future__ import annotations

from .contracts import PolicyUpdateProposal


def is_promotion_allowed(proposal: PolicyUpdateProposal) -> bool:
    return proposal.evidence_result_id is None and proposal.evidence_fingerprint is None and proposal.confidence >= 0.8
