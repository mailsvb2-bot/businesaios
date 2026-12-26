from __future__ import annotations

from dataclasses import dataclass

DIRECT_COST_VERIFICATION_CONTRACT = "direct_exact_clients_tsv_v1"
# Provider dates are Direct reporting days, not the business's local calendar.
DIRECT_REPORT_TIMEZONE = "Europe/Moscow"
DIRECT_REPORT_TIMEZONE_FIELD = "timezone"
# Immutable policy period basis: compatibility with persisted v1 and command payloads.
BUDGET_PERIOD_TIMEZONE_FIELD = "timezone"
DIRECT_ACCOUNT_READINESS_CONTRACT = "direct_exact_shared_balance_account_week_v1"


@dataclass(frozen=True)
class AdSignal:
    signal_id: str = ''
    channel: str = ''
    ctr: float = 0.0
