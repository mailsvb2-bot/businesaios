from __future__ import annotations

import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

from config.strategic_growth_policy import (
    DEFAULT_GROWTH_SIGNALS_POLICY,
    DEFAULT_GROWTH_STRATEGY_SERVICE_POLICY,
    GrowthStrategyServicePolicy,
)

from .backlog_store import (
    append_experiment,
    append_hypothesis,
    append_score,
    append_strategy_generated,
    append_strategy_snapshot,
    hypothesis_exists,
    list_backlog,
    load_generated_plan_for_decision,
    now_ms,
    set_hypothesis_state,
)
from .contracts import (
    GROWTH_PARTNERSHIP_VISIBILITY_NOTE,
    ExperimentSpecV1,
    GrowthGoalV1,
    GrowthHypothesisV1,
    GrowthSignalV1,
    StrategyPlanV1,
)
from .llm_generator import generate_hypotheses
from .plan_manifest import load_plan_manifest, persist_plan_manifest
from .scoring import rank_hypotheses, score_hypothesis
from .signals import _sales_funnel, build_signals, mature_funnel_loss

_GROWTH_ID_NAMESPACE = uuid.UUID("470d7825-fc2f-4ce9-bf89-f40954ecf226")


def market_funnel_hypothesis(event_store, record, *, tenant_id, business_id, selection=None):
    return next(market_funnel_hypotheses(event_store, ((record, selection),), tenant_id=tenant_id, business_id=business_id))


def market_funnel_hypotheses(event_store, selections, *, tenant_id, business_id):
    """One lazy, request-local CRM snapshot; every opportunity still requires exact independent proof."""
    now = datetime.now(UTC)
    @cache
    def funnel_read():
        return _sales_funnel(event_store, tenant_id=tenant_id, business_id=business_id,
                             now_ms=int(now.timestamp()*1000), policy=DEFAULT_GROWTH_SIGNALS_POLICY)
    for record, selection in selections:
        yield _market_funnel_hypothesis(event_store, record, tenant_id, business_id, selection, now, funnel_read)


def _market_funnel_hypothesis(event_store, record, tenant_id, business_id, selection, now, funnel_read):
    from contracts.platforms.market_intelligence_provider_catalog import public_market_profile

    if record is None or (record.tenant_id, record.business_id) != (tenant_id, business_id):
        return None
    provider = record.source
    profile = public_market_profile(provider)
    if (provider not in {"github_open_products", "ted_public_procurement"} or not profile
            or record.source_type != "market_intelligence_derived" or record.verification_status != "recorded"
            or record.labels.get("derived_kind") != profile["derived_kind"] or not record.refs):
        return None
    ted = provider == "ted_public_procurement"
    from application.opportunity import OpportunityProjector
    from contracts.opportunity import OpportunityNotFound

    if not isinstance(selection, dict) or set(selection) != {"market_opportunity_id", "market_review_revision"}:
        return None
    try:
        candidate = OpportunityProjector(event_store).public_market_candidate(tenant_id=tenant_id, business_id=business_id, opportunity_id=selection["market_opportunity_id"])
        opportunity, source, review = candidate["opportunity"], candidate["source"], candidate["review"] or {}
        payload = record.payload["payload"]
        summary = payload["summary"]
        rows = payload["notices" if ted else "repositories"]
        matched = [row for row in rows if (row["url"], row["title"]) == (source["url"], source["title"])]
        at = datetime.fromisoformat(summary["observed_at"].replace("Z", "+00:00"))
        if (at.tzinfo is None or opportunity["lifecycle_status"] != "active" or opportunity["stage_key"] != "research_prioritized"
                or opportunity["source_kind"] != profile["evidence_kind"] or summary["evidence_kind"] != profile["evidence_kind"]
                or source.get("provider", "github_open_products") != provider
                or len(matched) != 1 or matched[0]["evidence"]["not_customer_count"] is not True
                or (ted and any(source.get(field) != matched[0]["evidence"][field] for field in ("publication_date", "notice_type")))
                or candidate["revision"] != selection["market_review_revision"] or review.get("review_decision") != "prioritize"
                or source.get("research_focus") not in {"customer_need", "integration_feasibility", "competitive_features"}
                or source.get("evidence_id") != record.evidence_id or not payload.get("observation_id")
                or source.get("observation_id") != payload["observation_id"] or review.get("observation_id") != payload["observation_id"]
                or source.get("query") != payload["query"] or source.get("observed_at") != summary["observed_at"]):
            return None
    except (OpportunityNotFound, AttributeError, KeyError, TypeError, ValueError):
        return None
    if not now - timedelta(days=14) <= at <= now:
        return None
    funnel = funnel_read()
    ranked = sorted(funnel["loss_stages"].items(), key=lambda item: (-item[1], item[0]))
    total = funnel["total"]
    if funnel["basis"] != "sales_pipeline" or total["discovered"] < 30 or not ranked or ranked[0][1] < 10 or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
        return None
    stage, count = ranked[0]
    return GrowthHypothesisV1(stage="activation", channel="organic", title=f"Проверить причины потерь на этапе {stage}",
        mechanism=f"В наблюдаемой CRM-воронке {count} явных отказов на этапе {stage} из {total['discovered']} лидов. "
                  + ("Публичное извещение TED (в том числе давнее) даёт тему исследования, а не доказательство спроса, права участия или причины отказов."
                     if ted else "Открытые репозитории дают тему исследования, а не доказательство причины отказов."),
        expected_impact="Гипотеза: сравнить долю явных отказов на этапе в следующей сопоставимой выборке; эффект пока неизвестен.",
        effort="low", risk="low", metric="explicit_lost_stage_share", horizon_days=14, baseline=count / total["discovered"],
        action_hints={"advisory_only": True, "market_evidence_id": record.evidence_id, **selection, "market_source_url": source["url"], "research_focus": source["research_focus"], "scope": "BUSINESS",
                      "loss_stage": stage, "loss_count": count, "lead_count": total["discovered"], "window_end_ms": funnel["end_ms"],
                      "minimum_sample": 30, "budget_minor": 0, "buyer_demand_verified": False, "external_writes": False,
                      "review_key": f"market:{record.evidence_id}:{selection['market_opportunity_id']}:{candidate['revision']}:{stage}:{count}:{total['discovered']}"})


def mature_qualification_hypothesis(report):
    row = report["stages"][3]
    total, qualified = row["previous_stage_count"], row["current_stage_count"]
    if total < 30 or total-qualified < 10 or report["diagnostic_counts"].get("creation_evidence_unavailable"):
        return None
    fp = report["qualification_fingerprint"]
    return GrowthHypothesisV1(stage="activation", channel="organic", title="Проверить неполную квалификацию обращений",
        mechanism=f"В зрелой выборке {total} обращений: {qualified} подтверждённых квалификаций за первые 30 дней. Отсутствие записи не доказывает отказ клиента.",
        expected_impact="Проверить полноту фиксации потребности в следующей зрелой выборке. Прирост продаж и прибыль не доказаны.", effort="low", risk="low", metric="canonical_mature_lead_qualification_30d", horizon_days=30, baseline=qualified/total,
        action_hints={"advisory_only":True,"scope":"BUSINESS","budget_minor":0,"external_writes":False,"causality_proven":False,
            "mature_qualification_fingerprint":fp,"lead_count":total,"qualified_count":qualified,"minimum_sample":30,
            "evidence_refs":row["evidence_refs"],"evidence_ref_count":row["evidence_ref_count"],"review_lead_ids":row["review_lead_ids"],"review_key":"mature-qualification:"+fp})


def current_mature_qualification_hint(store, tenant, business):
    from application.lead.projector import LeadProjector
    scope = dict(tenant_id=tenant,business_id=business)
    return mature_qualification_hypothesis(mature_funnel_loss(LeadProjector(store).commercial_history(**scope), [], now_ms=now_ms(), proof_available=False, scope=scope))


class GrowthStrategyService:
    def __init__(self, *, event_store: Any, llm: Any | None = None, policy: GrowthStrategyServicePolicy | None = None, market_record=None, market_selection=None, mature_fingerprint=None) -> None:
        self._event_store = event_store
        self._llm = llm
        self._market_record, self._market_selection, self._mature_fingerprint = market_record, market_selection, mature_fingerprint
        self._policy = policy or DEFAULT_GROWTH_STRATEGY_SERVICE_POLICY

    def generate_backlog(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, goal: GrowthGoalV1 | None = None, n: int | None = None, model: str = "") -> StrategyPlanV1:
        plan, _proof_event_id = self.generate_backlog_with_proof(tenant_id=tenant_id, business_id=business_id, user_id=user_id, decision_id=decision_id, correlation_id=correlation_id, goal=goal, n=n, model=model)
        return plan

    def generate_backlog_with_proof(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, goal: GrowthGoalV1 | None = None, n: int | None = None, model: str = "") -> tuple[StrategyPlanV1, str]:
        tenant, business, user = str(tenant_id).strip(), str(business_id).strip(), str(user_id).strip()
        decision, correlation = str(decision_id).strip(), str(correlation_id).strip()
        if not tenant:
            raise RuntimeError("TENANT_ID_REQUIRED")
        if not business:
            raise RuntimeError("BUSINESS_ID_REQUIRED")
        if not user:
            raise RuntimeError("USER_ID_REQUIRED")
        if not decision:
            raise RuntimeError("DECISION_ID_REQUIRED")
        if not correlation:
            raise RuntimeError("CORRELATION_ID_REQUIRED")

        completed = load_generated_plan_for_decision(self._event_store, tenant_id=tenant, business_id=business, decision_id=decision)
        if completed is not None:
            manifest = load_plan_manifest(self._event_store, tenant_id=tenant, business_id=business, decision_id=decision)
            return (manifest[0], completed[1]) if manifest is not None else completed

        manifest = load_plan_manifest(self._event_store, tenant_id=tenant, business_id=business, decision_id=decision)
        if manifest is not None:
            plan = manifest[0]
        else:
            plan = self._build_plan(tenant_id=tenant, business_id=business, user_id=user, decision_id=decision, correlation_id=correlation, goal=goal or GrowthGoalV1(), n=n, model=model)
            persist_plan_manifest(self._event_store, tenant_id=tenant, business_id=business, user_id=user, decision_id=decision, correlation_id=correlation, plan=plan)

        self._persist_plan_details(plan=plan, tenant_id=tenant, business_id=business, user_id=user, decision_id=decision, correlation_id=correlation)
        completion_event_id = append_strategy_generated(
            self._event_store,
            tenant_id=tenant,
            business_id=business,
            user_id=user,
            decision_id=decision,
            correlation_id=correlation,
            goal=plan.goal,
            hypothesis_ids=tuple(h.hypothesis_id for h in plan.top_hypotheses),
            created_ms=int(plan.created_ms),
            notes=tuple(plan.notes),
        )
        durable = load_generated_plan_for_decision(self._event_store, tenant_id=tenant, business_id=business, decision_id=decision)
        if durable is not None:
            normalized = load_plan_manifest(self._event_store, tenant_id=tenant, business_id=business, decision_id=decision)
            return (normalized[0], durable[1]) if normalized is not None else durable
        return plan, completion_event_id

    def _build_plan(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, goal: GrowthGoalV1, n: int | None, model: str) -> StrategyPlanV1:
        if self._market_record is not None or self._mature_fingerprint is not None:
            hint = (current_mature_qualification_hint(self._event_store, tenant_id, business_id) if self._mature_fingerprint is not None else
                market_funnel_hypothesis(self._event_store, self._market_record, tenant_id=tenant_id, business_id=business_id, selection=self._market_selection))
            if hint is None or goal.constraints != (hint.action_hints["review_key"],):
                raise ValueError("market_funnel_evidence_insufficient_or_changed")
            return StrategyPlanV1(tenant_id=tenant_id, created_ms=now_ms(), goal=replace(goal, primary_stage="activation", kpi=hint.metric, horizon_days=hint.horizon_days if self._mature_fingerprint is not None else goal.horizon_days, target_delta_pct=0.0), signals=GrowthSignalV1(tenant_id=tenant_id, notes=("financial_evidence_unavailable",)),
                top_hypotheses=_stabilize_hypotheses((hint,), tenant_id=tenant_id, business_id=business_id, decision_id=decision_id),
                notes=(("mature_qualification_evidence_only" if self._mature_fingerprint is not None else "market_funnel_evidence_only"), "no_llm", "advisory_ranking_only", "decision_idempotent", "manifest_sealed"))
        signals = build_signals(self._event_store, tenant_id=tenant_id, business_id=business_id)
        hypothesis_count = self._policy.default_hypothesis_count if n is None else int(n)
        hypotheses: tuple[GrowthHypothesisV1, ...] = ()
        if self._llm is not None:
            excluded_channels = ("partnerships",) if self._policy.partnership_constraints_exclude(goal.constraints) else ()
            hypotheses = tuple(generate_hypotheses(self._llm, tenant_id=tenant_id, user_id=user_id, correlation_id=correlation_id, goal=goal, signals=signals, n=hypothesis_count, model=str(model or ""), excluded_channels=excluded_channels))
            llm_succeeded = bool(hypotheses)
        if not hypotheses:
            hypotheses = _fallback_hypotheses(tenant_id=tenant_id, business_id=business_id, decision_id=decision_id, signals=signals, goal=goal)
        hypotheses = _ensure_canonical_partnership_hypothesis(hypotheses, goal=goal, policy=self._policy)
        if not hypotheses:
            hypotheses = _ensure_canonical_partnership_hypothesis(_fallback_hypotheses(tenant_id=tenant_id, business_id=business_id, decision_id=decision_id, signals=signals, goal=goal), goal=goal, policy=self._policy)
        hypotheses = _stabilize_hypotheses(hypotheses, tenant_id=tenant_id, business_id=business_id, decision_id=decision_id)
        score_by_id = {item.hypothesis_id: item.score for item in rank_hypotheses(hypotheses)}
        ranked = tuple(sorted(hypotheses, key=lambda h: score_by_id.get(h.hypothesis_id, self._policy.zero_rank_score), reverse=True))
        visibility_notes = (GROWTH_PARTNERSHIP_VISIBILITY_NOTE,) if _partnership_relevant(goal, policy=self._policy) else ()
        return StrategyPlanV1(
            tenant_id=tenant_id,
            created_ms=now_ms(),
            goal=goal,
            signals=signals,
            top_hypotheses=ranked,
            notes=(("llm" if llm_succeeded else "llm_fallback") if self._llm is not None else "no_llm", "advisory_ranking_only", "decision_idempotent", "manifest_sealed", *visibility_notes),
        )

    def _persist_plan_details(self, *, plan: StrategyPlanV1, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str) -> None:
        append_strategy_snapshot(self._event_store, tenant_id=tenant_id, business_id=business_id, user_id=user_id, decision_id=decision_id, correlation_id=correlation_id, signals=plan.signals, goal=plan.goal)
        for hypothesis in plan.top_hypotheses:
            append_hypothesis(self._event_store, tenant_id=tenant_id, business_id=business_id, user_id=user_id, decision_id=decision_id, correlation_id=correlation_id, h=hypothesis)
            append_score(self._event_store, tenant_id=tenant_id, business_id=business_id, user_id=user_id, decision_id=decision_id, correlation_id=correlation_id, score=score_hypothesis(hypothesis))

    def backlog(self, *, tenant_id: str, business_id: str, limit: int | None = None):
        return list_backlog(self._event_store, tenant_id=str(tenant_id), business_id=str(business_id), limit=self._policy.default_backlog_limit if limit is None else int(limit))

    def accept_hypothesis(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, hypothesis_id: str, note: str = "") -> str:
        if not hypothesis_exists(self._event_store, tenant_id=str(tenant_id), business_id=str(business_id), hypothesis_id=str(hypothesis_id)):
            raise RuntimeError("GROWTH_HYPOTHESIS_NOT_FOUND_OR_FOREIGN")
        return set_hypothesis_state(self._event_store, tenant_id=str(tenant_id), business_id=str(business_id), user_id=str(user_id), decision_id=str(decision_id), correlation_id=str(correlation_id), hypothesis_id=str(hypothesis_id), state="accepted", note=str(note or ""))

    def reject_hypothesis(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, hypothesis_id: str, note: str = "") -> str:
        if not hypothesis_exists(self._event_store, tenant_id=str(tenant_id), business_id=str(business_id), hypothesis_id=str(hypothesis_id)):
            raise RuntimeError("GROWTH_HYPOTHESIS_NOT_FOUND_OR_FOREIGN")
        return set_hypothesis_state(self._event_store, tenant_id=str(tenant_id), business_id=str(business_id), user_id=str(user_id), decision_id=str(decision_id), correlation_id=str(correlation_id), hypothesis_id=str(hypothesis_id), state="rejected", note=str(note or ""))

    def create_experiment_from_hypothesis(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, h: GrowthHypothesisV1) -> ExperimentSpecV1:
        if h.action_hints.get("channel_selection_required"):
            raise ValueError("GROWTH_CHANNEL_SELECTION_REQUIRED")
        experiment_id = str(uuid.uuid5(_GROWTH_ID_NAMESPACE, f"experiment:{tenant_id}:{business_id}:{decision_id}:{h.hypothesis_id}"))
        experiment = ExperimentSpecV1(
            experiment_id=experiment_id,
            tenant_id=str(tenant_id),
            created_ms=now_ms(),
            hypothesis_id=str(h.hypothesis_id),
            name=str(h.title)[: self._policy.max_experiment_name_length],
            stage=h.stage,
            channel=h.channel,
            primary_metric=str(h.metric or "profit_minor"),
            duration_days=int(h.horizon_days or self._policy.default_duration_days),
            steps=_default_steps(h, policy=self._policy),
            payload=dict(h.action_hints or {}),
        )
        append_experiment(self._event_store, tenant_id=str(tenant_id), business_id=str(business_id), user_id=str(user_id), decision_id=str(decision_id), correlation_id=str(correlation_id), exp=experiment)
        return experiment


def _stable_hypothesis_id(*, tenant_id: str, business_id: str, decision_id: str, index: int) -> str:
    return str(uuid.uuid5(_GROWTH_ID_NAMESPACE, f"hypothesis:{tenant_id}:{business_id}:{decision_id}:{int(index)}"))


def _stabilize_hypotheses(hypotheses: tuple[GrowthHypothesisV1, ...], *, tenant_id: str, business_id: str, decision_id: str) -> tuple[GrowthHypothesisV1, ...]:
    created_ms = now_ms()
    return tuple(
        replace(h, hypothesis_id=_stable_hypothesis_id(tenant_id=str(tenant_id), business_id=str(business_id), decision_id=str(decision_id), index=index), tenant_id=str(tenant_id), business_id=str(business_id), created_ms=int(h.created_ms or created_ms))
        for index, h in enumerate(hypotheses)
    )


def _default_steps(h: GrowthHypothesisV1, *, policy: GrowthStrategyServicePolicy = DEFAULT_GROWTH_STRATEGY_SERVICE_POLICY) -> tuple[str, ...]:
    steps = list(policy.base_steps)
    if h.channel in policy.paid_channels:
        steps.insert(1, policy.paid_channel_creative_step)
    if h.stage == "retention":
        steps.insert(1, policy.retention_segment_step)
    return tuple(steps)


def _partnership_safety_hints() -> dict[str, Any]:
    return {
        "intent": "partnership_opportunity",
        "advisory_only": True,
        "discovery_mode": "read_only",
        "decision_core_required": True,
        "runtime_executor_required": True,
        "separate_decision_per_external_contact": True,
        "contact_policy_required": True,
        "followup_requires_delivery_and_no_reply_evidence": True,
    }


def _partnership_relevant(goal: GrowthGoalV1, *, policy: GrowthStrategyServicePolicy) -> bool:
    if policy.partnership_constraints_exclude(goal.constraints):
        return False
    return goal.primary_stage == "referral" or (goal.primary_stage == "acquisition" and policy.partnership_constraints_match(goal.constraints))


def _ensure_canonical_partnership_hypothesis(hypotheses: tuple[GrowthHypothesisV1, ...], *, goal: GrowthGoalV1, policy: GrowthStrategyServicePolicy) -> tuple[GrowthHypothesisV1, ...]:
    source = tuple(hypotheses or ())
    if policy.partnership_constraints_exclude(goal.constraints):
        return tuple(h for h in source if h.channel != "partnerships")
    safety, normalized, partner_seen = _partnership_safety_hints(), [], False
    for hypothesis in source:
        if hypothesis.channel == "partnerships":
            if partner_seen:
                continue
            partner_seen, hypothesis = True, replace(hypothesis, action_hints=dict(safety))
        normalized.append(hypothesis)
    normalized_tuple = tuple(normalized)
    if partner_seen or not _partnership_relevant(goal, policy=policy):
        return normalized_tuple
    return (
        *normalized_tuple,
        GrowthHypothesisV1(
            stage="referral" if goal.primary_stage == "referral" else "acquisition",
            channel="partnerships",
            title="Проверить партнёрский канал через владельцев уже собранных целевых аудиторий",
            mechanism="Проверить релевантных владельцев уже собранных аудиторий как read-only evidence; право на каждый внешний контакт остаётся только у DecisionCore и RuntimeExecutor.",
            expected_impact=f"Проверить партнёрский канал на горизонте {int(goal.horizon_days or policy.default_duration_days)} дней без обязательного paid spend",
            effort="medium",
            risk="low",
            metric="leads",
            horizon_days=int(goal.horizon_days or policy.default_duration_days),
            action_hints=safety,
        ),
    )


def _fallback_hypotheses(*, tenant_id: str, business_id: str, decision_id: str, signals: GrowthSignalV1, goal: GrowthGoalV1) -> tuple[GrowthHypothesisV1, ...]:
    now = int(time.time() * 1000)
    # Observed rankings are evidence, not an owner-selected delivery channel.
    review = {"advisory_only": True, "channel_selection_required": True, "external_writes": False}
    options = [
        ("activation", "organic", "Сократить путь до оплаты: 1 кнопка + готовый оффер",
         "Уменьшаем когнитивную нагрузку: после лида сразу даём 1 понятное предложение и кнопку оплаты.",
         "+10% conversion lead→purchase за 14 дней", "medium", "low", "conversion_lead_to_purchase_pct", int(goal.horizon_days or 14),
         {**review, "type": "offer_path_review", "flow": "offer_to_pay"}),
        ("retention", "organic", "Авто-followup через 24ч/72ч: полезность + кейс",
         "Тёплые лиды забывают. Триггеры возвращают внимание и доводят до покупки.",
         "+5-10% revenue в 14 дней", "low", "low", "revenue_minor", int(goal.horizon_days or 14),
         {**review, "type": "followup_review", "schedule": [24, 72]}),
    ]
    if "ads_apply_used" in set(signals.notes):
        options.append(("acquisition", "organic", "Обновить креативы (3 варианта) по боли/выгоде",
                        "Свежие креативы снижают CPM/CPC и дают больше лидов при том же бюджете.",
                        "+10% leads при том же spend за 14 дней", "medium", "medium", "leads",
                        int(goal.horizon_days or 14), {**review, "type": "ads_creative_review", "variants": 3}))
    options.append(("revenue", "organic", "Пакетирование: базовый + премиум (upsell)",
                    "Часть клиентов готова платить больше за быстрый результат/доп. поддержку.",
                    "+10% profit в 21 день", "high", "medium", "profit_minor", max(14, int(goal.horizon_days or 14)),
                    {"advisory_only": True, "external_writes": False, "type": "pricing_package", "tiers": ["basic", "premium"]}))
    return tuple(GrowthHypothesisV1(hypothesis_id=_stable_hypothesis_id(tenant_id=tenant_id, business_id=business_id,
        decision_id=decision_id, index=i), created_ms=now, tenant_id=str(tenant_id), stage=stage, channel=channel,
        title=title, mechanism=mechanism, expected_impact=impact, effort=effort, risk=risk, metric=metric,
        horizon_days=days, action_hints=hints) for i, (stage, channel, title, mechanism, impact, effort, risk, metric, days, hints) in enumerate(options))
