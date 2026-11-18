from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from acquisition import (
    AcquisitionFeasibilityRequest,
    AcquisitionHeadlessEntrypoint,
    create_acquisition_headless_entrypoint,
)
from presentation import AcquisitionViewModel, build_acquisition_view_model

CANON_HEADLESS_ACQUISITION_EXECUTION = True


@dataclass(frozen=True, slots=True)
class HeadlessAcquisitionExecution:
    """Canonical headless boundary for acquisition calculations.

    Important:
    - no duplicated acquisition math
    - no parallel decision logic
    - no UI rendering side effects
    """

    entrypoint: AcquisitionHeadlessEntrypoint

    def execute(self, payload: Mapping[str, Any] | AcquisitionFeasibilityRequest) -> AcquisitionViewModel:
        return build_acquisition_view_model(self.entrypoint.evaluate(payload))


def create_headless_acquisition_execution(
    *,
    entrypoint: AcquisitionHeadlessEntrypoint | None = None,
) -> HeadlessAcquisitionExecution:
    return HeadlessAcquisitionExecution(entrypoint=entrypoint or create_acquisition_headless_entrypoint())


def execute_headless_acquisition(
    payload: Mapping[str, Any] | AcquisitionFeasibilityRequest,
    *,
    entrypoint: AcquisitionHeadlessEntrypoint | None = None,
) -> AcquisitionViewModel:
    return create_headless_acquisition_execution(entrypoint=entrypoint).execute(payload)


def promotion_launch_preview(*, plan: Mapping[str, Any], sustainable: bool, provider: str,
                             connectors: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Pure review of the existing acquisition plan; never sends or spends."""
    daily = plan.get("recommended_daily_budget")
    daily_ok = isinstance(daily, int | float) and not isinstance(daily, bool) and 0 < daily < 1e12
    weekly_cap_minor = int(round(float(daily) * 7 * 100)) if daily_ok else 0
    capabilities = connectors.get(provider) or {}
    checks = [
        ("plan_feasible", bool(plan.get("feasible"))),
        ("economics_sustainable", bool(sustainable)),
        ("budget_cap_positive", weekly_cap_minor > 0),
        ("provider_known", bool(capabilities)),
        ("provider_write_capability", bool(capabilities.get("write"))),
        ("provider_verification_capability", bool(capabilities.get("verify"))),
        ("provider_production_ready", bool(capabilities.get("production_ready"))),
    ]
    blockers = [name for name, ok in checks if not ok]
    return {"mode": "dry_run", "provider": provider, "weekly_cap_minor": weekly_cap_minor, "currency": "RUB",
            "checks": [{"check": name, "passed": ok} for name, ok in checks], "blockers": blockers,
            "steps": ["ad_draft", "owner_approval_exact_cap", "provider_verification", "executor_publish"],
            "requires_human_approval": True, "apply_possible": not blockers,
            "spend_authorized": False, "provider_contacted": False}


from application.business_flows.projection import stable_id  # noqa: E402


def promotion_apply_plan(*, preview: Mapping[str, Any], ad: Mapping[str, Any], min_weekly_minor: int) -> dict[str, Any]:
    """P3-47: the governed apply plan; pure. Every step is a business_admin@v1 op that runs through
    /actions/execute -> DecisionCore -> executor: ad draft -> exact-cap approval request -> owner approve ->
    executor publish (publish_decision + the canonical reviewed ads gateway). Nothing is executed here."""
    from application.business_flows import ad_proposals as ap

    if preview.get('blockers'):
        raise PermissionError('promotion_apply_blocked')
    if not isinstance(ad, Mapping) or set(ad) != {'title', 'text', 'url'}:
        raise ValueError('promotion_ad_fields_invalid')
    title, text, url = (" ".join(str(ad[k] or '').split()) for k in ('title', 'text', 'url'))
    drafted = ap.draft(f"{title} | {text} | {url}")
    cap = int(preview['weekly_cap_minor'])
    if cap < int(min_weekly_minor):
        raise ValueError('promotion_weekly_cap_below_minimum')
    did, cur = drafted['draft_id'], str(preview.get('currency') or 'RUB')
    approval_id = stable_id('appr', did)
    return {
        'mode': 'apply', 'provider': preview['provider'], 'draft_id': did, 'approval_id': approval_id,
        'weekly_cap_minor': cap, 'currency': cur, 'approval_title': ap.approval_title(drafted['title'], cap, cur),
        'action_type': 'business_admin@v1', 'next_boundary': '/actions/execute', 'execution_allowed': False,
        'spend_authorized': False, 'provider_contacted': False,
        'operations': [
            {'step': 'ad_draft', 'op': 'ad_draft', 'arg': f"{drafted['title']} | {drafted['text']} | {drafted['url']}"},
            {'step': 'request_exact_cap_approval', 'op': 'ad_consent', 'arg': f"{did} | {cap // 100}.{cap % 100:02d} {cur}"},
            {'step': 'owner_approves_exact_cap', 'op': 'approve', 'arg': approval_id},
            {'step': 'executor_publish', 'op': 'ad_publish', 'arg': did},
        ],
    }


__all__ = [
    'CANON_HEADLESS_ACQUISITION_EXECUTION', 'promotion_apply_plan', 'promotion_launch_preview', 'HeadlessAcquisitionExecution',
    'create_headless_acquisition_execution', 'execute_headless_acquisition',
]
