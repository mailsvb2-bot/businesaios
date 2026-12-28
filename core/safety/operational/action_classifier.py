from __future__ import annotations

from dataclasses import dataclass, replace

from contracts.action_budget import (
    allowed_ad_funding_command,
    allowed_growth_advisory_command,
    allowed_owner_booking_command,
    allowed_owner_cost_command,
    allowed_owner_publication_command,
    crm_owner_work_coordinates,
    program_completion_coordinates,
    sales_ai_source_coordinates,
)
from contracts.action_impact_contract import ActionCategory, ActionExecutionContext
from core.safety.controls.action_budget.models import is_budget_free_text_message, is_routine_reply
from core.safety.operational.action_registry import (
    TEXT_DELIVERY_INTERACTION,
    USER_REPLY_INTERACTION,
    OperationalActionRegistry,
)
from core.safety.operational.action_spec import ActionOperationalSpec

CANON_OPERATIONAL_ACTION_CLASSIFIER = True


@dataclass(frozen=True)
class ClassifiedAction:
    spec: ActionOperationalSpec
    action_name: str
    category: ActionCategory
    is_known: bool = True


class ActionClassifier:
    """
    Canonical classifier.

    This classifier must not infer semantics from action name prefixes.
    It only trusts declarative registry specs.
    Unknown actions fail closed.
    """

    def __init__(self, registry: OperationalActionRegistry) -> None:
        self._registry = registry

    def classify(self, ctx: ActionExecutionContext) -> ClassifiedAction:
        ctx.validate()
        spec = self._registry.get(ctx.action_name)
        if str(ctx.payload.get("tenant_id") or "") == ctx.tenant_id and (allowed_growth_advisory_command(ctx.action_name, ctx.payload) or allowed_ad_funding_command(ctx.action_name, ctx.payload) or allowed_owner_booking_command(ctx.action_name,ctx.payload) or allowed_owner_publication_command(ctx.action_name,ctx.payload) or allowed_owner_cost_command(ctx.action_name,ctx.payload) or crm_owner_work_coordinates(ctx.action_name, ctx.payload) is not None):
            spec = ActionOperationalSpec(action_name=ctx.action_name, category=ActionCategory.INTERNAL_WRITE, dimensions={"interaction": "local_management"})
        if str(ctx.payload.get("tenant_id") or "") == ctx.tenant_id and sales_ai_source_coordinates(ctx.action_name, ctx.payload) is not None:
            # Explicit advisory inference, not outreach or a free local-management action.
            spec = ActionOperationalSpec(action_name=ctx.action_name, category=ActionCategory.EXECUTION, dimensions={"interaction":"advisory_generation"})
        if spec is None:
            unknown = ActionOperationalSpec(
                action_name=ctx.action_name,
                category=ActionCategory.UNKNOWN,
                requires_human_approval=True,
            )
            unknown.validate()
            return ClassifiedAction(
                spec=unknown,
                action_name=ctx.action_name,
                category=unknown.category,
                is_known=False,
            )
        spec.validate()
        if str(ctx.payload.get("tenant_id") or "") == str(ctx.tenant_id):
            if (program_completion_coordinates(ctx.action_name, ctx.payload) is not None
                    and ctx.payload.get("user_id") == ctx.payload.get("actor_id") == ctx.metadata.get("actor_id")
                    and (ctx.metadata.get("authenticated_command") or {}).get("source") == "authenticated_api"):
                spec = replace(spec, category=ActionCategory.INTERNAL_WRITE, is_outbound=False, outbound_count=0, dimensions={"interaction": "local_management"})
            interaction = (USER_REPLY_INTERACTION if is_routine_reply(ctx.action_name, ctx.payload)
                           else TEXT_DELIVERY_INTERACTION if is_budget_free_text_message(ctx.action_name, ctx.payload)
                           else None)
            if interaction:
                spec = replace(spec, dimensions={**spec.dimensions, "interaction": interaction})
        return ClassifiedAction(
            spec=spec,
            action_name=ctx.action_name,
            category=spec.category,
            is_known=True,
        )


__all__ = [
    "ActionClassifier",
    "ClassifiedAction",
]
