from __future__ import annotations

from dataclasses import dataclass

DIRECT_COST_VERIFICATION_CONTRACT = "direct_exact_clients_tsv_v1"
DIRECT_ACCOUNT_READINESS_CONTRACT = "direct_exact_shared_balance_account_week_v1"


@dataclass(frozen=True)
class AdSignal:
    signal_id: str = ''
    channel: str = ''
    ctr: float = 0.0
