import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { confirmDiscovery, confirmObservation, confirmBlueprint, confirmDecision, confirmMeasurement, confirmSuggestions, confirmSavedBlueprint } from "./processJourneyEvidence.mjs";
import "./DiscoverBuildMeasurePanel.css";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
function money(value) {
  if (!value || !Number.isSafeInteger(value.amount_minor) || !value.currency) return "—";
  try {
    return new Intl.NumberFormat("ru-RU", {
      style: "currency",
      currency: value.currency,
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(Number(value.amount_minor) / 100);
  } catch {
    return `${Number(value.amount_minor) / 100} ${value.currency}`;
  }
}

function percent(value) {
  const number = value;
  return typeof number === "number" && Number.isFinite(number) ? `${(number * 100).toLocaleString("ru-RU", { maximumFractionDigits: 1 })}%` : "—";
}

const SUGGESTION_LABELS = {
  lead_intake: "Обработка новых обращений", deal_followup: "Ведение сделок", order_processing: "Обработка заказов",
  support_case_handling: "Обращения в поддержку", customer_message_reply: "Ответы на сообщения клиентов"
};

const emptyObservation = () => ({
  process_key: "", occurred_at: "", manual_minutes: "", actor_cost_per_hour: "",
  direct_loss: "", revenue_at_risk: "", currency: "RUB", automation_fit: "0.7", operational_risk: "0.3",
});
const pendingRetryWindowMs = 60_000; // Shorter than the existing canonical request lease (300s).
export function DiscoverBuildMeasurePanel({ enabled, tenantId, businessId, sessionKey, onRecordObservation, onDiscover, onBuild, onMeasure, onRunBlueprintDecision, onPrepareAction, onLoadSuggestions }) {
  const [snapshot, setSnapshot] = useState(null);
  const [selected, setSelected] = useState(null);
  const [blueprint, setBlueprint] = useState(null);
  const [decisionResult, setDecisionResult] = useState(null);
  const [historicalDecision, setHistoricalDecision] = useState(false);
  const [measurement, setMeasurement] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [statusText, setStatusText] = useState("");
  const [pending, setPending] = useState(null);
  const [observation, setObservation] = useState(emptyObservation);
  const [suggestions, setSuggestions] = useState(null);
  const generation = useRef(0), locked = useRef(false), pendingRef = useRef(null), confirmed = useRef(new Map());
  const owner = { tenantId, businessId };
  const clearPlan = () => { setBlueprint(null); setDecisionResult(null); setHistoricalDecision(false); setMeasurement(null); };

  useLayoutEffect(() => {
    generation.current++; locked.current=false; pendingRef.current=null; confirmed.current.clear();
    setSnapshot(null); setSelected(null); clearPlan(); setPending(null); setObservation(emptyObservation());
    setSuggestions(null); setBusy(""); setError(""); setStatusText("");
    return () => {generation.current++;};
  }, [enabled,tenantId,businessId,sessionKey,onDiscover]);

  const opportunities = Array.isArray(snapshot?.opportunities) ? snapshot.opportunities : [];
  const savedBlueprints = Array.isArray(snapshot?.saved_blueprints) ? snapshot.saved_blueprints : [];
  const selectedOpportunity = useMemo(() => opportunities.find(item => item.opportunity_id === selected) || null, [opportunities,selected]);
  const start = kind => {
    if (!enabled || locked.current) return null;
    locked.current=true;setBusy(kind);setError("");setStatusText("");
    const token=generation.current;
    return {current:()=>generation.current===token, finish:()=>{if(generation.current===token){locked.current=false;setBusy("");}}};
  };
  function acceptDiscovery(result) {
    const checked=confirmDiscovery(result,owner);
    setSnapshot(checked);setSelected(checked.opportunities[0]?.opportunity_id??null);clearPlan();
  }
  async function loadSuggestions() {
    if (!onLoadSuggestions || pendingRef.current) return;
    const run=start("suggest");if(!run)return;
    try{const result=confirmSuggestions(await onLoadSuggestions(),owner);if(run.current())setSuggestions(result);}
    catch{if(run.current()){setSuggestions(null);setError("Подтверждённые события сейчас недоступны. Факт можно ввести вручную.");}}
    finally{run.finish();}
  }
  function applySuggestion(item) {
    if (locked.current || pendingRef.current) return;
    const last = item?.last_occurred_at ? new Date(item.last_occurred_at) : null;
    const local = last && !Number.isNaN(last.getTime()) ? new Date(last.getTime() - last.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "";
    setObservation(current => ({ ...current, process_key:String(item?.process_key||""), occurred_at:local }));
    setStatusText(`Черновик заполнен из подтверждённых событий (${item?.occurrences||0} за 30 дней). Проверьте время и затраты и сохраните факт сами.`);
  }
  async function discover() {
    if(!onDiscover || pendingRef.current)return;
    const run=start("discover");if(!run)return;
    setSnapshot(null);setSelected(null);clearPlan();
    try{const result=await onDiscover();if(run.current())acceptDiscovery(result);}
    catch{if(run.current())setError("Не удалось безопасно прочитать процессные факты. Никаких действий не выполнено.");}
    finally{run.finish();}
  }
  function reopenSaved(plan) {
    if(locked.current || pendingRef.current)return;
    try {
      const checked=confirmSavedBlueprint(plan,owner);
      clearPlan();setSelected(null);setBlueprint(checked);
      setHistoricalDecision(checked.decision_recorded);
      const previous=confirmed.current.get(checked.blueprint.blueprint_id);
      if(previous && checked.decision_recorded===true)setDecisionResult(confirmDecision(previous,owner,checked));
      setError("");setStatusText(checked.decision_recorded===true ? "Ранее переданная цель восстановлена из серверной истории. Проверка эффекта использует исходный план и новые факты." : checked.decision_recorded===null ? "Состояние передачи цели не подтверждено; повторная передача заблокирована." : "Ранее сохранённый план восстановлен. Цель ещё не передана.");
    } catch { clearPlan();setError("Исторический план не подтверждён."); }
  }
  function selectOpportunity(item) {
    if (locked.current || pendingRef.current || selected===item.opportunity_id)return;
    generation.current++;setSelected(item.opportunity_id);clearPlan();setError("");setStatusText("");
  }

  function newAttempt(kind, body, extra={}) {
    return Object.freeze({kind,body:Object.freeze(body),key:crypto.randomUUID(),createdAt:Date.now(),startedAt:performance.now(),...extra});
  }
  const retryAllowed = attempt => !attempt.blocked && Date.now() >= attempt.createdAt &&
    Date.now()-attempt.createdAt < pendingRetryWindowMs && performance.now() >= attempt.startedAt && performance.now()-attempt.startedAt < pendingRetryWindowMs;
  function setAttempt(attempt) {pendingRef.current=attempt;setPending(attempt);}
  function clearAttempt() {pendingRef.current=null;setPending(null);}

  async function executeAttempt(attempt) {
    if(!attempt || pendingRef.current!==attempt)return;
    if(!retryAllowed(attempt)){if(!attempt.blocked){setAttempt(Object.freeze({...attempt,blocked:true}));setError("Окно безопасного повтора истекло. Повторное выполнение заблокировано.");}return;}
    const run=start(attempt.kind);if(!run)return;
    try{
      if(attempt.kind==="record"){
        const result=await onRecordObservation(attempt.body,attempt.key);
        if(!run.current())return;
        confirmObservation(result,owner,attempt.body);
        clearAttempt();setSnapshot(null);setSelected(null);clearPlan();
        setObservation(current=>({...current,occurred_at:"",manual_minutes:"",direct_loss:"",revenue_at_risk:""}));
        setStatusText("Факт сохранён как owner-asserted evidence с серверным ID. Он не считается автоматически подтверждённой финансовой потерей.");
        try{const fresh=await onDiscover?.();if(run.current())acceptDiscovery(fresh);}
        catch{if(run.current())setError("Факт сохранён, но обновить возможности не удалось. Повторите только поиск.");}
      } else if(attempt.kind==="build"){
        const result=await onBuild(attempt.opportunity,attempt.body,attempt.key);
        if(!run.current())return;
        const checked=confirmBlueprint(result,owner,attempt.opportunity,attempt.body);
        const saved=savedBlueprints.find(plan=>plan.blueprint.blueprint_id===checked.blueprint.blueprint_id);
        if(saved){
          confirmSavedBlueprint(saved,owner);
          if(saved.decisioncore_advisory.metadata.baseline_fingerprint!==checked.decisioncore_advisory.metadata.baseline_fingerprint)throw Error("process_evidence_unconfirmed");
          setHistoricalDecision(saved.decision_recorded);
          if(saved.decision_recorded===true)setStatusText("Для этого плана уже подтверждён результат DecisionCore.");
        }
        const previous=confirmed.current.get(checked.blueprint.blueprint_id);
        const receipt=previous?confirmDecision(previous,owner,checked):null;
        clearAttempt();setBlueprint(checked);
        if(receipt){setDecisionResult(receipt);setStatusText("Для этого плана уже подтверждён результат DecisionCore.");}
      } else if(attempt.kind==="decision"){
        const result=await onRunBlueprintDecision(attempt.plan.blueprint.blueprint_id,attempt.key);
        if(!run.current())return;
        const checked=confirmDecision(result,owner,attempt.plan);
        confirmed.current.set(attempt.plan.blueprint.blueprint_id,checked);
        setSnapshot(old=>old && Array.isArray(old.saved_blueprints) ? {...old,saved_blueprints:old.saved_blueprints.map(plan=>plan.blueprint.blueprint_id===attempt.plan.blueprint.blueprint_id ? {...plan,decision_recorded:true} : plan)} : old);
        clearAttempt();setDecisionResult(checked);
        setStatusText("Цель передана существующему DecisionCore. Это ещё не доказательство исполнения вмешательства.");
      }
    }catch(requestError){
      if(!run.current())return;
      // A server rejection or an absent exact receipt is not a new execution permit.
      const definitive=requestError?.serverResponded===true && [400,403,404,422].includes(Number(requestError.httpStatus));
      const blocked=requestError?.message==="process_evidence_unconfirmed" || requestError?.serverResponded===true;
      if(definitive && attempt.kind!=="decision"){clearAttempt();setError("Сервер отклонил запрос. Уточните исходные данные.");}
      else {
        const next=Object.freeze({...attempt,blocked});
        setAttempt(next);
        setError(blocked?"Точная квитанция не подтверждена. Повторная отправка заблокирована; проверьте состояние у владельца процесса.":"Ответ сервера потерян. Можно повторить только этот же запрос с исходным ключом, пока действует короткое окно.");
      }
    }finally{run.finish();}
  }
  async function recordObservation() {
    if (!onRecordObservation || !observation.process_key.trim() || !observation.occurred_at || pendingRef.current || locked.current)return;
    const minor=value=>String(value||"").trim()===""?null:Math.round(Number(value)*100);
    try{
      const body={process_key:observation.process_key.trim(),occurred_at:new Date(observation.occurred_at).toISOString(),
        manual_minutes:Number(observation.manual_minutes||0),actor_cost_per_hour_minor:minor(observation.actor_cost_per_hour),
        direct_loss_minor:minor(observation.direct_loss),revenue_at_risk_minor:minor(observation.revenue_at_risk),
        currency:observation.currency.trim().toUpperCase(),automation_fit:Number(observation.automation_fit),operational_risk:Number(observation.operational_risk)};
      const request=newAttempt("record",body);setAttempt(request);await executeAttempt(request);
    }catch{setError("Проверьте дату и числовые поля.");}
  }
  async function build() {
    if(!selectedOpportunity || !onBuild || pendingRef.current || locked.current)return;
    clearPlan();
    const body={owner_goal:`Снизить потери процесса ${selectedOpportunity.process_key}, сохраняя действующие ограничения безопасности`,expected_coverage:0.5};
    const request=newAttempt("build",body,{opportunity:selectedOpportunity});
    setAttempt(request);await executeAttempt(request);
  }
  async function sendGoal() {
    if(!blueprint?.blueprint?.blueprint_id || !onRunBlueprintDecision || decisionResult || historicalDecision!==false || pendingRef.current || locked.current)return;
    const id=blueprint.blueprint.blueprint_id;
    const previous=confirmed.current.get(id);if(previous){setDecisionResult(previous);return;}
    setMeasurement(null);
    const request=newAttempt("decision",{}, {plan:blueprint,key:`process-decision-${id}`});
    setAttempt(request);await executeAttempt(request);
  }
  async function prepareAction() {
    if (!decisionResult || !onPrepareAction || pendingRef.current) return;
    const run=start("action");if(!run)return;
    try{await onPrepareAction(decisionResult);if(run.current())setStatusText("Черновик передан в существующий Центр действий. Получатель и внешнее выполнение по-прежнему требуют обычных проверок и approval.");}
    catch{if(run.current())setError("Этот результат нельзя безопасно передать в Центр действий. Никакое внешнее действие не выполнено.");}
    finally{run.finish();}
  }
  async function measure() {
    if(!blueprint?.blueprint?.blueprint_id || !onMeasure || (!decisionResult && historicalDecision!==true) || pendingRef.current)return;
    const run=start("measure");if(!run)return;
    const plan=blueprint;setMeasurement(null);
    try{
      const result=await onMeasure(plan.blueprint.blueprint_id);
      if(!run.current())return;
      const checked=confirmMeasurement(result,owner,plan);
      setMeasurement(checked);
      if(checked.status==="intervention_not_verified")setStatusText("Измерение ещё не открыто: сервер пока не подтвердил фактическое вмешательство/исполнение, связанное с этим blueprint.");
      else if(checked.status==="insufficient_after_evidence")setStatusText("Вмешательство подтверждено, но после него пока недостаточно данных для честного сравнения.");
    }catch{if(run.current())setError("Измерение отклонено из-за недостатка или несогласованности серверных доказательств. Нули не подставлялись.");}
    finally{run.finish();}
  }

  const decisionStep = Array.isArray(decisionResult?.steps) ? decisionResult.steps[0] : null;
  const canPrepareAction = Boolean(
    onPrepareAction && decisionResult?.run_id && typeof decisionStep?.decision_id==="string" && decisionStep.decision_id &&
      typeof decisionStep?.action_id==="string" && decisionStep.action_id && decisionStep.action === "send_message@v1" && decisionStep.executed===false
  );
  const roi = measurement?.status === "ok" ? measurement?.measurement || null : null;

  return (
    <section className="dbm-panel" aria-labelledby="dbm-title">
      <div className="dbm-heading">
        <div>
          <p className="eyebrow">Discover → Build → Measure</p>
          <h3 id="dbm-title">Где бизнес теряет время и деньги</h3>
          <p>Сначала подтверждённые факты, затем безопасный blueprint, затем измерение только после серверно подтверждённого вмешательства.</p>
        </div>
        <button type="button" className="ghost small" disabled={!enabled || Boolean(busy) || Boolean(pending)} onClick={discover}>
          {busy === "discover" ? "Ищем…" : "Найти потери"}
        </button>
      </div>

      <div className="dbm-steps" aria-label="Этапы Discover Build Measure">
        <span className={snapshot ? "done" : "active"}>1. Discover</span>
        <span className={blueprint ? "done" : snapshot ? "active" : ""}>2. Build</span>
        <span className={roi ? "done" : decisionResult || historicalDecision===true ? "active" : ""}>3. Measure</span>
      </div>

      <details className="dbm-evidence-entry">
        <summary>Добавить реальный факт о повторяющемся процессе</summary>
        <p>Введите одно фактическое выполнение процесса. {PUBLIC_BRAND} выдаст evidence ID на сервере; браузер не задаёт доверие, tenant или business.</p>
        {onLoadSuggestions ? <div className="dbm-suggestions">
          <button type="button" className="ghost small" disabled={!enabled || Boolean(busy) || Boolean(pending)} onClick={loadSuggestions}>{busy === "suggest" ? "Ищем события…" : "Заполнить из подтверждённых данных"}</button>
          {suggestions && !suggestions.length ? <small>Подтверждённых событий CRM, заказов и операций за 30 дней нет — введите факт вручную.</small> : null}
          {suggestions?.length ? <div className="dbm-suggestion-list">{suggestions.map((item) => <button type="button" className="ghost small" key={item.process_key} disabled={Boolean(busy) || Boolean(pending)} onClick={() => applySuggestion(item)}>{SUGGESTION_LABELS[item.process_key] || item.process_key} · {item.occurrences}</button>)}</div> : null}
        </div> : null}
        <div className="dbm-form-grid">
          <label><span>Процесс</span><input disabled={Boolean(busy) || Boolean(pending)} value={observation.process_key} onChange={(e) => setObservation({ ...observation, process_key: e.target.value })} placeholder="например, follow_up_клиента" /></label>
          <label><span>Когда произошло</span><input disabled={Boolean(busy) || Boolean(pending)} type="datetime-local" value={observation.occurred_at} onChange={(e) => setObservation({ ...observation, occurred_at: e.target.value })} /></label>
          <label><span>Ручное время, мин</span><input disabled={Boolean(busy) || Boolean(pending)} type="number" min="0" value={observation.manual_minutes} onChange={(e) => setObservation({ ...observation, manual_minutes: e.target.value })} /></label>
          <label><span>Стоимость часа сотрудника</span><input disabled={Boolean(busy) || Boolean(pending)} type="number" min="0" step="0.01" value={observation.actor_cost_per_hour} onChange={(e) => setObservation({ ...observation, actor_cost_per_hour: e.target.value })} /></label>
          <label><span>Прямая потеря</span><input disabled={Boolean(busy) || Boolean(pending)} type="number" min="0" step="0.01" value={observation.direct_loss} onChange={(e) => setObservation({ ...observation, direct_loss: e.target.value })} /></label>
          <label><span>Деньги под риском</span><input disabled={Boolean(busy) || Boolean(pending)} type="number" min="0" step="0.01" value={observation.revenue_at_risk} onChange={(e) => setObservation({ ...observation, revenue_at_risk: e.target.value })} /></label>
          <label><span>Валюта</span><input disabled={Boolean(busy) || Boolean(pending)} value={observation.currency} maxLength={3} onChange={(e) => setObservation({ ...observation, currency: e.target.value })} /></label>
          <label><span>Пригодность к автоматизации 0–1</span><input disabled={Boolean(busy) || Boolean(pending)} type="number" min="0" max="1" step="0.1" value={observation.automation_fit} onChange={(e) => setObservation({ ...observation, automation_fit: e.target.value })} /></label>
          <label><span>Операционный риск 0–1</span><input disabled={Boolean(busy) || Boolean(pending)} type="number" min="0" max="1" step="0.1" value={observation.operational_risk} onChange={(e) => setObservation({ ...observation, operational_risk: e.target.value })} /></label>
        </div>
        <p className="dbm-note">Стоимость и потери здесь — утверждение владельца. Они не становятся verified money без соответствующего качества evidence.</p>
        <button type="button" className="secondary" disabled={!enabled || Boolean(busy) || Boolean(pending) || !observation.process_key.trim() || !observation.occurred_at} onClick={recordObservation}>
          {busy === "record" ? "Сохраняем…" : "Сохранить факт"}
        </button>
      </details>

      {error ? <div className="error-box inline-error" role="alert">{error}</div> : null}
      {statusText ? <div className="dbm-note" role="status">{statusText}</div> : null}
      {pending ? <div className="dbm-note"><button type="button" className="ghost" disabled={Boolean(busy) || !retryAllowed(pending)} onClick={() => void executeAttempt(pending)}>Повторить исходный запрос</button><small>Новый ключ не создаётся. Если результат не подтверждён или окно повтора истекло, повторное выполнение заблокировано.</small></div> : null}

      {snapshot?.status === "insufficient_process_evidence" ? (
        <div className="dbm-empty">Пока недостаточно серверных процессных фактов. Система не придумывает потери.</div>
      ) : null}

      {opportunities.length ? (
        <div className="dbm-grid">
          <aside className="dbm-list" aria-label="Найденные возможности">
            {opportunities.map((item) => (
              <button
                type="button"
                key={item.opportunity_id}
                className={selectedOpportunity?.opportunity_id === item.opportunity_id ? "selected" : ""}
                disabled={Boolean(busy) || Boolean(pending)} onClick={() => selectOpportunity(item)}
              >
                <strong>{item.process_key}</strong>
                <span>Приоритет {item.priority_score} / 100 · уверенность {percent(item.confidence)}</span>
              </button>
            ))}
          </aside>

          {selectedOpportunity ? (
            <article className="dbm-card">
              <p className="eyebrow">Discover</p>
              <h4>Найдена повторяющаяся потеря</h4>
              <div className="dbm-metrics">
                <div><small>Ручное время / 30 дней</small><strong>{selectedOpportunity.manual_minutes_per_30d ?? "—"} мин</strong></div>
                <div><small>Подтверждённая потеря / 30 дней</small><strong>{money(selectedOpportunity.realized_loss_per_30d)}</strong></div>
                <div><small>Деньги под риском</small><strong>{money(selectedOpportunity.revenue_at_risk_per_30d)}</strong></div>
                <div><small>Качество денег</small><strong>{selectedOpportunity.money_status || "—"}</strong></div>
              </div>
              <p className="dbm-note">Деньги под риском показываются отдельно и не считаются уже потерянными.</p>
              <button type="button" disabled={Boolean(busy) || Boolean(pending)} onClick={build}>
                {busy === "build" ? "Готовим…" : "Подготовить безопасный план"}
              </button>
            </article>
          ) : null}
        </div>
      ) : null}

      {snapshot && snapshot.saved_blueprints===undefined && <p className="dbm-note">История прежних планов не подтверждена этой версией сервера.</p>}
      {savedBlueprints.length>0 && <section aria-label="Сохранённые планы автоматизации" className="dbm-card">
        <h4>Сохранённые планы автоматизации</h4>
        <p>Планы сохраняют исходную базу до вмешательства. Новые факты не переписывают эту базу.</p>
        {savedBlueprints.map(plan=><article key={plan.blueprint.blueprint_id} className="timeline-row">
          <strong>{plan.blueprint.process_key} · {plan.blueprint.goal}</strong>
          <span>{plan.decision_recorded===true?"Передача цели зафиксирована; эффект проверяется отдельно":plan.decision_recorded===false?"Цель ещё не передана":"Статус передачи неизвестен"}</span>
          <button type="button" className="ghost" disabled={Boolean(busy)||Boolean(pending)} onClick={()=>reopenSaved(plan)}>Открыть сохранённый план № {plan.blueprint.blueprint_id.slice(-8)}</button>
        </article>)}
      </section>}
      {blueprint?.blueprint ? (
        <article className="dbm-card dbm-build-card">
          <p className="eyebrow">Build</p>
          <h4>{blueprint.blueprint.goal}</h4>
          <p>Стартовый режим: <strong>{blueprint.blueprint.initial_stage}</strong>. Blueprint не является исполняемым действием и сам не повышает автономность.</p>
          <div className="dbm-actions">
            <button type="button" className="secondary" disabled={!onRunBlueprintDecision || Boolean(decisionResult) || historicalDecision!==false || Boolean(busy) || Boolean(pending)} onClick={sendGoal}>
              {busy === "decision" ? "Передаём…" : "Передать цель в DecisionCore"}
            </button>
            {canPrepareAction ? <button type="button" disabled={Boolean(busy) || Boolean(pending)} onClick={prepareAction}>{busy === "action" ? "Передаём…" : "В Центр действий"}</button> : null}
            <button type="button" className="ghost" disabled={(!decisionResult && historicalDecision!==true) || Boolean(busy) || Boolean(pending)} onClick={measure}>
              {busy === "measure" ? "Проверяем доказательства…" : "Проверить результат"}
            </button>
          </div>
          <small>Даже после DecisionCore Measure откроется только при серверно подтверждённом intervention proof и фактах, возникших после него.</small>
        </article>
      ) : null}

      {roi ? (
        <article className="dbm-card dbm-measure-card">
          <p className="eyebrow">Measure</p>
          <h4>Что изменилось после подтверждённого вмешательства</h4>
          <div className="dbm-metrics">
            <div><small>Сэкономлено ручного времени / 30 дней</small><strong>{roi.manual_minutes_saved_per_30d ?? "—"} мин</strong></div>
            <div><small>Валовая экономия / 30 дней</small><strong>{money(roi.gross_savings_per_30d)}</strong></div>
            <div><small>Стоимость автоматизации / 30 дней</small><strong>{money(roi.intervention_cost_per_30d)}</strong></div>
            <div><small>Чистый эффект / 30 дней</small><strong>{money(roi.net_benefit_per_30d)}</strong></div>
          </div>
          {roi.baseline && roi.comparison_period ? <div className="dbm-metrics dbm-before-after" aria-label="База и период сравнения">
            <div><small>База до действия</small><strong>{roi.baseline.manual_minutes_per_30d ?? "—"} мин / 30 дней</strong><span>{roi.baseline.observations} фактов · {String(roi.comparison_period.baseline_start).slice(0, 10)} — {String(roi.comparison_period.baseline_end).slice(0, 10)}</span></div>
            <div><small>После действия</small><strong>{roi.after?.manual_minutes_per_30d ?? "—"} мин / 30 дней</strong><span>{roi.after?.observations ?? 0} фактов · {String(roi.comparison_period.after_start).slice(0, 10)} — {String(roi.comparison_period.after_end).slice(0, 10)}</span></div>
            <div><small>Измеренный эффект</small><strong>{roi.measured_effect?.manual_minutes_saved_per_30d ?? "—"} мин</strong><span>Чистая экономия: {money(roi.measured_effect?.net_benefit_per_30d)}</span></div>
            <div><small>Уверенность</small><strong>{roi.confidence?.score ?? "—"}</strong><span>{roi.confidence?.evidence_grade} · {roi.confidence?.comparison_design}</span></div>
          </div> : null}
          <div className="dbm-proof">
            <strong>Доказательность: {roi.evidence_grade}</strong>
            <span>{roi.copy?.causal_note || "—"}</span>
          </div>
        </article>
      ) : null}
    </section>
  );
}
