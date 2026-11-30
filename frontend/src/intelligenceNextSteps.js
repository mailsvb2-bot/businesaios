const NEXT_STEP_COPY = Object.freeze({
  low_offer_ctr: {
    title: "Усилить предложение и путь к покупке",
    goal: "Найти безопасный способ увеличить переходы по предложению и конверсию в покупку на основе фактов моего бизнеса",
    why: "Аналитика видит мало переходов после показа предложения.",
    surfaceId: "acquisition-planner-title",
    surfaceLabel: "Открыть расчёт привлечения",
    workflow: Object.freeze({ route: "ads", requires: "ads" })
  },
  low_retention: {
    title: "Вернуть больше клиентов",
    goal: "Найти безопасный способ увеличить повторные продажи и возврат клиентов на основе истории контактов моего бизнеса",
    why: "Аналитика видит низкую долю возвращающихся клиентов.",
    surfaceId: "business-customers-title",
    surfaceLabel: "Открыть клиентов",
    workflow: Object.freeze({ route: "customers", requires: "send" })
  },
  high_blocked_decision_ratio: {
    title: "Разобрать, почему решения блокируются",
    goal: "Разобрать причины частых блокировок решений и предложить безопасный путь улучшения без ослабления правил и подтверждений владельца",
    why: "Заметная доля решений останавливается действующими правилами безопасности.",
    surfaceId: "business-operations-title",
    surfaceLabel: "Открыть центр действий",
    workflow: Object.freeze({ route: "sales", requires: "none" })
  },
  latency_degraded: {
    title: "Разобрать замедление системы",
    goal: "Определить причину ухудшения скорости BusinessAIOS и предложить безопасный следующий шаг без внешних действий",
    why: "В подтверждённых измерениях скорость системы хуже обычной.",
    surfaceId: "business-intelligence-title",
    surfaceLabel: "Остаться в анализе",
    workflow: Object.freeze({ route: "ai", requires: "none" })
  },
  latency_critical: {
    title: "Разобрать критическое замедление",
    goal: "Определить причину критической задержки BusinessAIOS и предложить безопасный план восстановления без внешних действий",
    why: "Подтверждённые измерения показывают критическую задержку.",
    surfaceId: "business-intelligence-title",
    surfaceLabel: "Остаться в анализе",
    workflow: Object.freeze({ route: "ai", requires: "none" })
  },
  low_revenue_signal: {
    title: "Найти путь к подтверждённой выручке",
    goal: "Найти следующий безопасный шаг к росту подтверждённых покупок на основе текущей воронки и данных моего бизнеса",
    why: "За текущее окно пока мало подтверждённых сигналов успешной покупки.",
    surfaceId: "acquisition-planner-title",
    surfaceLabel: "Открыть расчёт привлечения",
    workflow: Object.freeze({ route: "ads", requires: "crm" })
  }
});

export function buildIntelligenceNextSteps(reasons) {
  if (!Array.isArray(reasons)) return [];
  const seen = new Set();
  return reasons.flatMap((reason) => {
    const key = String(reason || "");
    const step = NEXT_STEP_COPY[key];
    if (!step || seen.has(key)) return [];
    seen.add(key);
    return [{ reason: key, ...step }];
  }).slice(0, 3);
}

// P2-39: a next step opens its canonical workflow together with its readiness state instead of only
// scrolling. Readiness is derived from facts the workspace already proved (provider truth, approval
// path, sales source); it never enables an action by itself and never calls the network.
const READINESS_COPY = Object.freeze({
  ready: "Готово: путь подтверждён",
  analysis_only: "Только анализ и план",
  needs_connection: "Нужно подключение",
  needs_send_path: "Нужен канал с подтверждением отправки",
  needs_crm: "Нужен источник продаж с подтверждённым чтением"
});

export function nextStepReadiness(step, facts = {}) {
  const requires = String(step?.workflow?.requires || "none");
  let state = "ready";
  if (requires === "none") state = "ready";
  else if (requires === "ads") state = "analysis_only";
  else if (!facts.readConfirmed) state = "needs_connection";
  else if (requires === "send" && !facts.sendReady) state = "needs_send_path";
  else if (requires === "crm" && !facts.crmReady) state = "needs_crm";
  return { state, label: READINESS_COPY[state] };
}

export function openNextStepWorkflow(step, facts, onOpenWorkflow) {
  if (!step || typeof onOpenWorkflow !== "function") return null;
  const readiness = nextStepReadiness(step, facts);
  const handoff = { reason: step.reason, title: step.title, route: step.workflow?.route || "", surfaceId: step.surfaceId, readiness };
  onOpenWorkflow(handoff);
  return handoff;
}
