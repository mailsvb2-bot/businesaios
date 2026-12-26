from __future__ import annotations

from typing import Any

from runtime.execution.context import current_execution_business_id
from runtime.growth import GrowthStrategyService
from runtime.handlers.delivery_contract import delivery_kwargs
from runtime.ports.effects import EffectsPort

CANON_THIN_HANDLER = True
ACTION_NAME = "growth_strategy_backlog@v1"


def _required_text(payload: dict[str, Any], key: str) -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise RuntimeError(f"{key.upper()}_REQUIRED")
    return value


def _business_id(payload: dict[str, Any]) -> str:
    business = str(payload.get("business_id") or current_execution_business_id() or "").strip()
    if not business:
        raise RuntimeError("BUSINESS_ID_REQUIRED")
    return business


def handle_growth_strategy_backlog(payload: dict[str, Any], effects: EffectsPort, env: Any, *, event_store: Any) -> Any:
    body = dict(payload or {})
    tenant_id = _required_text(body, "tenant_id")
    business_id = _business_id(body)
    user_id = _required_text(body, "user_id")
    decision_id = str(env.decision.decision_id)
    correlation_id = str(env.decision.correlation_id)

    service = GrowthStrategyService(event_store=event_store, llm=None)
    backlog = service.backlog(
        tenant_id=tenant_id,
        business_id=business_id,
        limit=int(body.get("limit") or 30),
    )

    text, markup = _render_backlog(backlog)
    return effects.send_message(
        decision_id=decision_id,
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        business_id=business_id,
        user_id=user_id,
        text=text,
        reply_markup=markup,
        callback_query_id=body.get("callback_query_id"),
        critical=False,
        track_event_type=ACTION_NAME,
        track_payload={"tenant_id": tenant_id, "business_id": business_id},
        **delivery_kwargs(body),
    )


def _render_backlog(backlog):
    lines = ["📋 Гипотезы роста", ""]
    keyboard = []
    if not backlog:
        lines.append("Гипотез пока нет. Нажмите «Сгенерировать гипотезы» в разделе «Стратегия роста».")
    for index, (hypothesis, score, state) in enumerate(backlog[:20], 1):
        score_text = f"{score.score:.0f}" if score else "-"
        lines.append(f"{index}) {hypothesis.title}  (score={score_text}, state={state})")
        lines.append(
            f"   [{hypothesis.stage}/{('канал не выбран' if hypothesis.action_hints.get('channel_selection_required') else hypothesis.channel)}] metric={hypothesis.metric} horizon={hypothesis.horizon_days}d"
        )
        lines.append(f"   id={hypothesis.hypothesis_id}")
        if str(state) in {"accepted", "rejected", "archived"}:  # already decided: no repeat buttons
            continue
        keyboard.append(
            [
                {
                    "text": f"✅ Принять {index}",
                    "callback_data": f"growth:accept:{hypothesis.hypothesis_id}",
                },
                {
                    "text": "❌",
                    "callback_data": f"growth:reject:{hypothesis.hypothesis_id}",
                },
            ]
        )
    keyboard.append([{"text": "⬅️ Назад", "callback_data": "growth:menu"}])
    return "\n".join(lines).strip(), {"inline_keyboard": keyboard}
