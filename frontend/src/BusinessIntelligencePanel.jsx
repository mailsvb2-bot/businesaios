import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import "./BusinessIntelligencePanel.css";
import { buildIntelligenceNextSteps, nextStepReadiness, openNextStepWorkflow } from "./intelligenceNextSteps.js";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
const AD_CABINET_REFRESH_ENABLED = import.meta.env.VITE_BAI_AD_CABINET_REFRESH === "true";
const REASON_COPY = {
  low_offer_ctr: "Мало переходов после показа предложения",
  low_retention: "Мало клиентов возвращается повторно",
  high_blocked_decision_ratio: "Слишком много решений останавливается правилами безопасности",
  latency_degraded: "Ответы системы стали медленнее обычного",
  latency_critical: "Система отвечает слишком медленно",
  low_revenue_signal: "Пока мало подтверждённых сигналов выручки",
  no_major_issues_detected: "Крупных проблем по доступным данным не обнаружено"
};

const HIGHLIGHT_COPY = {
  offer_ctr_not_collapsed: "Воронка показа предложения не выглядит обрушенной",
  returning_users_present: "Есть возвращающиеся клиенты",
  execution_path_operational: "Контур исполнения решений работает",
  latency_within_budget: "Скорость системы в рабочем диапазоне",
  revenue_signal_present: "Есть подтверждённый сигнал выручки"
};

function percent(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `${(number * 100).toLocaleString("ru-RU", { maximumFractionDigits: 1 })}%` : "—";
}

function moneyFromMinor(value, currency = "") {
  const minor = Number(value);
  const normalizedCurrency = String(currency || "").trim().toUpperCase();
  if (!Number.isSafeInteger(minor) || !normalizedCurrency) return "—";
  try {
    const formatter = new Intl.NumberFormat("ru-RU", { style: "currency", currency: normalizedCurrency, minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return formatter.format(minor / 100);
  } catch { return "—"; }
}

function metric(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toLocaleString("ru-RU", { maximumFractionDigits: 2 }) : "—";
}

function humanText(value, dictionary = {}) {
  const key = String(value || "");
  return dictionary[key] || key.replaceAll("_", " ");
}

function goalOutcome(result) {
  const step = Array.isArray(result?.steps) ? result.steps[0] : null;
  const status = String(step?.status || "").toLowerCase();
  if (status === "approval_required" || status === "operator_required") {
    return { kind: "approval", title: "Нужно ваше подтверждение", text: "DecisionCore подготовил следующий шаг, но эта кнопка не выполняет внешнее действие." };
  }
  if (status === "blocked_by_policy") {
    return { kind: "blocked", title: "Остановлено правилами безопасности", text: "Система не выполнила действие, которое не прошло действующие ограничения." };
  }
  if (result?.completed) {
    return { kind: "done", title: "Шаг разобран", text: "DecisionCore завершил разбор этого шага и сохранил результат в канонической памяти бизнеса." };
  }
  return { kind: "neutral", title: "Результат получен", text: "DecisionCore вернул следующий шаг. Эта кнопка не выполняет внешние действия." };
}

function PatternList({ title, items, empty }) {
  return <div className="intelligence-list"><strong>{title}</strong>{items?.length ? <ul>{items.slice(0, 5).map((item) => <li key={String(item)}>{humanText(item)}</li>)}</ul> : <small>{empty}</small>}</div>;
}

function publicRepoUrl(value, kind = "public_repository_activity") {
  try {
    const url = new URL(value);
    const valid = kind === "public_procurement_notice" ? /^https:\/\/ted\.europa\.eu\/en\/notice\/[0-9]{1,8}-[0-9]{4}\/html$/.test(value) : url.protocol === "https:" && url.hostname === "github.com" && !url.username && !url.password;
    return valid ? url.href : null;
  } catch { return null; }
}

const RESEARCH_REVIEW = {prioritize: "В приоритет исследования", archive: "В архив исследования"};
const researchRevision = value => /^opportunity:[a-f0-9]{64}$/.test(value || "");
const sameResearchSource = (a, b) => ["ingress", "owner_confirmed", "observation_id", "query", "url", "research_focus", "title", "observed_at", "provider", "publication_date", "notice_type", "evidence_id"]
  .every(key => a?.[key] === b?.[key]);
const RESEARCH_FOCUS = {
  customer_need: "Проверка потребности клиентов",
  integration_feasibility: "Проверка возможности интеграции",
  competitive_features: "Сравнение функций продукта"
};
export function PublicMarketObservationPanel({ enabled, tenantId, businessId, sessionKey, readSelection, onObserve, onQualify, onListCandidates, onLoadHistorical }) {
  const [query, setQuery] = useState("");
  const [source, setSource] = useState("github_open_products");
  const ted = source === "ted_public_procurement";
  const queryValid = ted ? /^CPV [0-9]{8}$/.test(query.trim()) : query.trim().length >= 3;
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [history, setHistory] = useState([]);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const pending = useRef(null);
  const [candidates, setCandidates] = useState([]);
  const [researchFocus, setResearchFocus] = useState("");
  const [candidateBusy, setCandidateBusy] = useState(false);
  const [candidateError, setCandidateError] = useState("");
  const candidateGeneration = useRef(0);
  const [reviewIntent, setReviewIntent] = useState(null);

  const isCandidate = (row) => row?.opportunity?.tenant_id === tenantId
    && row.opportunity.business_id === businessId && ["public_repository_activity", "public_procurement_notice"].includes(row.opportunity.source_kind)
    && row.source?.ingress === "public_market_owner_qualification" && row.source.owner_confirmed === true
    && (row.opportunity.source_kind !== "public_procurement_notice" || (row.source.provider === "ted_public_procurement" && typeof row.source.publication_date === "string" && typeof row.source.notice_type === "string"))
    && row.source.observation_id && RESEARCH_FOCUS[row.source.research_focus] && publicRepoUrl(row.source.url, row.opportunity.source_kind)
    && row.opportunity.expected_value_minor === null && row.opportunity.currency === null
    && researchRevision(row.revision) && ["active", "archived"].includes(row.opportunity.lifecycle_status)
    && ["research_candidate", "research_prioritized"].includes(row.opportunity.stage_key)
    && (row.review === null || (row.review?.ingress === "public_market_owner_review"
      && researchRevision(row.review.expected_revision) && row.review.expected_revision !== row.revision
      && row.review.observation_id === row.source.observation_id && Boolean(RESEARCH_REVIEW[row.review.review_decision])
      && (row.review.review_decision === "archive" ? row.opportunity.lifecycle_status === "archived"
        : row.opportunity.lifecycle_status === "active" && row.opportunity.stage_key === "research_prioritized")));
  useEffect(() => {
    const token = ++candidateGeneration.current;
    setCandidates([]); setReviewIntent(null); setResearchFocus(""); setCandidateError(""); setCandidateBusy(false);
    if (enabled && onListCandidates) {
      setCandidateBusy(true);
      onListCandidates().then(value => {
        if (token !== candidateGeneration.current) return;
        if (value?.tenant_id !== tenantId || value.business_id !== businessId || !Array.isArray(value.candidates)
            || value.candidates.some(row => !isCandidate(row))) throw new Error("unverified_candidate_list");
        setCandidates(value.candidates);
      }).catch(() => { if (token === candidateGeneration.current) setCandidateError("Список сохранённых тем не подтверждён."); })
        .finally(() => { if (token === candidateGeneration.current) setCandidateBusy(false); });
    }
    return () => { candidateGeneration.current += 1; };
  }, [tenantId, businessId, sessionKey, enabled]);

  const qualify = async (row) => {
    if (!enabled || !result || !onQualify || !researchFocus || candidateBusy) return;
    const token = ++candidateGeneration.current;
    setCandidateBusy(true); setCandidateError("");
    try {
      const saved = await onQualify({...(result.historical ? {evidence_id: result.evidence_id} : {query: result.query, observation_key: result.qualificationKey,
        observation_id: result.observation_id, ...(result.provider === "ted_public_procurement" ? {provider: result.provider} : {})}), source_url: row.url, research_focus: researchFocus, confirmed_research_candidate: true});
      if (token !== candidateGeneration.current) return;
      if (!isCandidate(saved)
          || (result.historical && saved.source.evidence_id !== result.evidence_id) || saved.opportunity.source_kind !== result.summary.evidence_kind || saved.source.observation_id !== result.observation_id || saved.source.url !== row.url || saved.source.research_focus !== researchFocus)
        throw new Error("unverified_candidate_save");
      setCandidates(items => [...items.filter(item => item.opportunity.opportunity_id !== saved.opportunity.opportunity_id), saved]);
    } catch {
      if (token === candidateGeneration.current) setCandidateError("Сохранение не подтверждено. Можно повторить без создания дубля.");
    } finally { if (token === candidateGeneration.current) setCandidateBusy(false); }
  };


  const review = async (item, decision) => {
    if (!enabled || candidateBusy || !onQualify || reviewIntent?.revision !== item.revision || reviewIntent.decision !== decision) return;
    const token = ++candidateGeneration.current;
    setCandidateBusy(true); setCandidateError("");
    const exact = (row) => isCandidate(row) && row.opportunity.opportunity_id === item.opportunity.opportunity_id
      && sameResearchSource(row.source, item.source) && row.review?.expected_revision === item.revision
      && row.review.review_decision === decision && row.revision !== item.revision;
    const accept = (row) => {
      if (!exact(row)) throw Error("unverified_research_review");
      if (token !== candidateGeneration.current) return;
      setCandidates(items => items.map(old => old.opportunity.opportunity_id === row.opportunity.opportunity_id ? row : old));
      setReviewIntent(null);
    };
    try {
      accept(await onQualify({opportunity_id: item.opportunity.opportunity_id, expected_revision: item.revision,
        review_decision: decision, confirmed_review: true}));
    } catch {
      if (token !== candidateGeneration.current) return;
      try {
        const value = await onListCandidates();
        if (value?.tenant_id !== tenantId || value.business_id !== businessId || !Array.isArray(value.candidates)
            || value.candidates.some(row => !isCandidate(row))) throw Error("unverified_candidate_list");
        const row = value.candidates.find(row => row.opportunity.opportunity_id === item.opportunity.opportunity_id);
        if (exact(row)) accept(row);
        else if (token === candidateGeneration.current) {
          setCandidates(value.candidates); setReviewIntent(null);
          setCandidateError("Изменение не подтверждено. Проверьте обновлённый статус и выберите действие снова.");
        }
      } catch {
        if (token === candidateGeneration.current) setCandidateError("Изменение не подтверждено. Можно повторить тот же запрос.");
      }
    } finally { if (token === candidateGeneration.current) setCandidateBusy(false); }
  };

  useLayoutEffect(() => {
    generation.current += 1;
    pending.current = null;
    setSource("github_open_products"); setQuery(""); setConfirmed(false); setResult(null); setHistory([]); setError(""); setBusy(false);
    return () => { generation.current += 1; };
  }, [tenantId, businessId, sessionKey, enabled]);

  const changeQuery = (event) => {
    generation.current += 1;
    pending.current = null;
    setQuery(event.target.value); setResearchFocus(""); setConfirmed(false); setResult(null); setError(""); setBusy(false);
  };
  const loadHistorical = async () => {
    if (!enabled || busy || candidateBusy || !onLoadHistorical) return;
    const token = ++generation.current;
    pending.current = null; setBusy(true); setHistory([]); setResult(null); setError(""); setResearchFocus("");
    try {
      const data = await onLoadHistorical();
      if (token !== generation.current) return;
      if (data?.tenant_id !== tenantId || data.business_id !== businessId || data.buyer_demand_verified !== false || data.write_actions_enabled !== false || !Array.isArray(data.observations)) throw Error("unverified_history");
      setHistory(data.observations.filter(row => typeof row.evidence_id === "string" && row.evidence_id && typeof row.query === "string" && typeof row.observation_id === "string" &&
        ["public_repository_activity", "public_procurement_notice"].includes(row.summary?.evidence_kind) && Number.isFinite(Date.parse(row.summary.observed_at)) &&
        Date.now() >= Date.parse(row.summary.observed_at) && Date.now() - Date.parse(row.summary.observed_at) <= 14*86400000).map(row => {
          const procurement = row.summary.evidence_kind === "public_procurement_notice";
          const records = (procurement ? row.notices : row.repositories);
          if (!Array.isArray(records) || records.length > 10 || records.some(r=>r.evidence?.not_customer_count !== true || !publicRepoUrl(r.url, row.summary.evidence_kind) || typeof r.title !== "string")) throw Error("unverified_history_sources");
          return {...row, provider:procurement ? "ted_public_procurement" : "github_open_products", historical:true,
            records:records.map(r=>({...r.evidence, title:r.title, url:r.url}))};
        }));
    } catch { if (token === generation.current) setError("Сохранённые наблюдения не подтверждены."); }
    finally { if (token === generation.current) setBusy(false); }
  };
  const selectHistorical = event => {
    const row = history.find(item=>item.evidence_id===event.target.value);
    if (!row || busy || candidateBusy) return;
    ++generation.current; pending.current=null; setSource(row.provider); setQuery(row.query); setResult(row); setResearchFocus(""); setConfirmed(false);
  };
  const submit = async (event) => {
    event.preventDefault();
    if (!enabled || !confirmed || busy || !onObserve || !queryValid) return;
    const requestedQuery = query.trim().replace(/\s+/g, " ");
    if (pending.current?.active) return;
    if (pending.current?.query !== requestedQuery) pending.current = {query: requestedQuery, key: crypto.randomUUID()};
    const request = pending.current;
    request.active = true;
    const token = ++generation.current;
    setBusy(true); setError(""); setResult(null);
    try {
      const observed = await onObserve({ query: requestedQuery, confirmed_public_query: true, ...(ted ? {provider: source} : {}) }, request.key);
      if (token !== generation.current) return;
      if (observed?.status !== "verified_observation" || observed?.provider !== source
          || observed.tenant_id !== tenantId || observed.business_id !== businessId || observed.query !== requestedQuery
          || typeof observed.observation_id !== "string" || !observed.observation_id
          || observed.commercial_action_executed !== false || observed.ad_spend !== false
          || observed.summary?.evidence_kind !== (ted ? "public_procurement_notice" : "public_repository_activity")
          || !observed.summary?.observed_at || !Array.isArray(observed.records)
          || (ted && (!Number.isSafeInteger(observed.summary.matching_public_notices) || observed.summary.matching_public_notices < observed.records.length || observed.records.length > 10 || observed.records.some(row => !publicRepoUrl(row.url, observed.summary.evidence_kind) || typeof row.publication_date !== "string" || typeof row.notice_type !== "string")))) {
        throw new Error("unverified_market_observation");
      }
      pending.current = null;
      setResult({...observed, qualificationKey: request.key});
    } catch (failure) {
      if (token !== generation.current) return;
      // A transport failure can mean the observation was already saved. Retry
      // the same request; a new occurrence requires a confirmed outcome.
      const terminal = failure?.httpStatus === 422 || (failure?.httpStatus === 409 && failure?.message === "rejected_terminal_failed");
      if (terminal) pending.current = null;
      setError("Источник не подтвердил наблюдение. Новые факты не показаны. " + (terminal ? "Запрос завершён без результата; можно начать новый." : "Повтор проверит тот же запрос."));
    } finally {
      request.active = false;
      if (token === generation.current) setBusy(false);
    }
  };

  return <article className="intelligence-card public-market-card" aria-labelledby="public-market-title">
    <div><p className="eyebrow">Автономный коммерческий рост · источники</p><h3 id="public-market-title">Наблюдение за открытыми продуктами</h3></div>
    <p className="muted-text">{ted ? "Бесплатные опубликованные объявления о закупках из европейской системы TED: активность извещений по CPV, не число покупателей, спрос, продажи или право на участие. Дата публикации может быть давней. Заявки и сообщения не отправляются." : "Бесплатное чтение публичного поиска GitHub. Оно показывает активность разработчиков и открытые продукты, а не число покупателей, продажи, прибыль или размер рынка. Реклама и сообщения не запускаются."}</p>
    <form className="public-market-form" onSubmit={submit}>
      <label>Источник наблюдений<select value={source} disabled={!enabled || busy || candidateBusy} onChange={(event) => { setSource(event.target.value); changeQuery({target: {value: ""}}); }}><option value="github_open_products">GitHub — открытые продукты</option><option value="ted_public_procurement">TED — публичные закупки ЕС</option></select></label>
      <label>{ted ? "Код категории CPV" : "Публичная тема поиска"}<input value={query} onChange={changeQuery} maxLength={120} placeholder={ted ? "CPV 30000000" : "Например, appointment scheduling"} disabled={!enabled || busy || candidateBusy} /></label>
      <button type="button" role="checkbox" aria-checked={confirmed} className="public-market-confirm" disabled={!enabled || busy}
        onPointerDown={readSelection?.begin} onPointerMove={readSelection?.move} onPointerCancel={readSelection?.cancel}
        onClick={event => { if (!readSelection || readSelection.finish(event)) setConfirmed(value => !value); }}>
        <span className="public-market-check" aria-hidden="true">{confirmed ? "✓" : ""}</span><span>В теме нет персональных данных или конфиденциальной информации бизнеса.</span>
      </button>
      <button className="primary small" type="submit" disabled={!enabled || !confirmed || busy || candidateBusy || !queryValid}
        onPointerDown={readSelection?.begin} onPointerMove={readSelection?.move} onPointerCancel={readSelection?.cancel}
        onClick={event => { if (readSelection && !readSelection.finish(event)) event.preventDefault(); }}>{busy ? "Читаем источник…" : "Получить рыночные наблюдения"}</button>
    </form>
    {onLoadHistorical && <button className="ghost" type="button" disabled={!enabled || busy || candidateBusy} onClick={loadHistorical}>Показать сохранённые наблюдения</button>}
    {history.length>0 && <label>Сохранённое наблюдение<select value={result?.historical ? result.evidence_id : ""} disabled={busy || candidateBusy} onChange={selectHistorical}><option value="">Выберите наблюдение</option>{history.map(row=><option key={row.evidence_id} value={row.evidence_id}>{row.query} · {row.summary.observed_at}</option>)}</select></label>}
    {error ? <p className="error-box inline-error" role="alert">{error}</p> : null}
    {result ? <div className="public-market-result" aria-live="polite">
      <strong>Подтверждённое наблюдение · {ted ? "TED" : "GitHub"}</strong>
      <small>Время источника: {result.summary.observed_at}{(result.summary.observation_replayed || result.historical) ? " · сохранённый результат" : ""}</small>
      <span>{ted ? "Найдено опубликованных извещений" : "Найдено публичных репозиториев"}: {metric(ted ? result.summary.matching_public_notices : result.summary.matching_public_repositories)}. Показано: {result.records.length}{result.summary.sample_limited ? " (ограниченная выборка)" : ""}.</span>
      {onQualify && result.records.length ? <label>Цель проверки
        <select value={researchFocus} disabled={!enabled || candidateBusy} onChange={event => setResearchFocus(event.target.value)}>
          <option value="">Выберите цель</option>{Object.entries(RESEARCH_FOCUS).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
        </select></label> : null}
      {result.records.length ? <ul>{result.records.map((row, i) => <li key={row.url || i}>
        {publicRepoUrl(row.url, result.summary.evidence_kind) ? <a href={publicRepoUrl(row.url, result.summary.evidence_kind)} target="_blank" rel="noreferrer">{row.title}</a> : <strong>{row.title}</strong>}
        {row.description ? <p>{row.description}</p> : null}<small>{ted ? `Публикация: ${row.publication_date} · тип: ${row.notice_type}` : <>Звёзды: {metric(row.stars)} · форки: {metric(row.forks)}</>}</small>
        {onQualify && publicRepoUrl(row.url, result.summary.evidence_kind) ? <div><button type="button" className="secondary small"
          disabled={!enabled || candidateBusy || !researchFocus || candidates.some(item => item.source.observation_id === result.observation_id && item.source.url === row.url && item.source.research_focus === researchFocus)}
          onClick={() => qualify(row)}>Сохранить для проверки</button></div> : null}
      </li>)}</ul> : <p>Источник подтвердил пустую выборку. Это не означает отсутствия спроса.</p>}
    </div> : null}
    {candidateError ? <p className="error-box inline-error" role="alert">{candidateError}</p> : null}
    {candidates.length ? <div className="public-market-result" aria-live="polite">
      <strong>Сохранённые темы для проверки</strong>
      <p className="muted-text">Это направления исследования по выбору владельца, не лиды и не прогноз выручки. Приоритетные темы проверяются первыми; архив сохраняет источник и решение владельца.</p>
      <ul>{[...candidates].sort((a,b) => Number(a.opportunity.lifecycle_status === "archived") - Number(b.opportunity.lifecycle_status === "archived")
        || Number(b.opportunity.stage_key === "research_prioritized") - Number(a.opportunity.stage_key === "research_prioritized")).map(item => <li key={item.opportunity.opportunity_id}>
        <a href={publicRepoUrl(item.source.url, item.opportunity.source_kind)} target="_blank" rel="noreferrer">{item.source.title}</a>
        <p>{RESEARCH_FOCUS[item.source.research_focus]} · {item.source.query} · {item.source.observed_at}{item.source.publication_date ? ` · опубликовано ${item.source.publication_date}` : ""}</p>
        <small>{item.opportunity.lifecycle_status === "archived" ? "В архиве" : item.opportunity.stage_key === "research_prioritized" ? "Приоритет исследования" : "Тема сохранена"} · не подтверждена коммерчески</small>
        {item.review && <small>Подтверждённое решение: {RESEARCH_REVIEW[item.review.review_decision]}</small>}
        {item.opportunity.lifecycle_status === "active" && <div>
          {Object.entries(RESEARCH_REVIEW).filter(([decision]) => decision === "archive" || item.opportunity.stage_key === "research_candidate")
            .map(([decision, label]) => <button key={decision} className="secondary small" type="button" disabled={!enabled || candidateBusy}
              onClick={() => setReviewIntent({revision: item.revision, decision})}>{label}</button>)}
          {reviewIntent?.revision === item.revision && <div role="group" aria-label="Подтверждение решения исследования">
            <p>{RESEARCH_REVIEW[reviewIntent.decision]}: {item.source.title}. Это не подтверждает спрос и не запускает коммерческие действия.</p>
            <button type="button" className="primary small" disabled={candidateBusy} onClick={() => review(item, reviewIntent.decision)}>Подтвердить решение</button>
            <button type="button" className="secondary small" disabled={candidateBusy} onClick={() => setReviewIntent(null)}>Не менять</button>
          </div>}
        </div>}
      </li>)}</ul>
    </div> : null}
  </article>;
}

export function BusinessIntelligencePanel({ enabled, initialGoal, onLoad, onRunGoal, onPrepareAction, onOpenSurface, onLoadAdCabinet, onSyncAdCabinet, onOpenWorkflow, readinessFacts, marketObservation }) {
  const [snapshot, setSnapshot] = useState({ analytics: null, memory: null, recentRuns: [], errors: [] });
  const [loading, setLoading] = useState(Boolean(enabled));
  const [loadError, setLoadError] = useState("");
  const [goal, setGoal] = useState(initialGoal || "Улучшить результаты бизнеса");
  const [goalBusy, setGoalBusy] = useState(false);
  const [goalError, setGoalError] = useState("");
  const [goalResult, setGoalResult] = useState(null);
  const [handoffBusy, setHandoffBusy] = useState(false);
  const [handoffError, setHandoffError] = useState("");
  const [adCabinet, setAdCabinet] = useState(null);
  const [adBusy, setAdBusy] = useState(false);
  const [adError, setAdError] = useState("");
  const refreshAdCabinet = async () => {
    if (!enabled || !onSyncAdCabinet || !onLoadAdCabinet || adBusy) return;
    setAdBusy(true);
    setAdError("");
    try {
      const proof = await onSyncAdCabinet();
      const state = String(proof?.status || "").toLowerCase();
      if (state !== "ok" && state !== "completed") throw new Error("action_not_confirmed");
      const response = await onLoadAdCabinet();
      if (!response?.cabinet || !Array.isArray(response.cabinet.campaigns)) throw new Error("readback_missing");
      setAdCabinet(response.cabinet);
    } catch {
      setAdError("Чтение рекламного кабинета не подтверждено. Ничего не опубликовано и не потрачено.");
    } finally {
      setAdBusy(false);
    }
  };


  const readGeneration = useRef(0);
  const refresh = useCallback(async (initial = false) => {
    if (!enabled || !onLoad) return;
    const generation = ++readGeneration.current;
    setLoading(true);
    setLoadError("");
    try {
      const next = await onLoad(initial === true);
      if (generation !== readGeneration.current) return;
      setSnapshot({ analytics: next?.analytics || null, memory: next?.memory || null, recentRuns: Array.isArray(next?.recentRuns) ? next.recentRuns : [], errors: Array.isArray(next?.errors) ? next.errors : [] });
    } catch {
      if (generation === readGeneration.current) setLoadError("Не удалось обновить анализ. Остальные функции кабинета продолжают работать.");
    } finally {
      if (generation === readGeneration.current) setLoading(false);
    }
  }, [enabled, onLoad]);

  // A changed scope/session invalidates all pending reads before the next
  // paint. An earlier request is never allowed to overwrite the new view.
  useLayoutEffect(() => {
    ++readGeneration.current;
    setSnapshot({ analytics: null, memory: null, recentRuns: [], errors: [] });
    setLoadError("");
    setLoading(Boolean(enabled));
    return () => { ++readGeneration.current; };
  }, [enabled, onLoad]);
  useEffect(() => { void refresh(true); }, [refresh]);

  const dashboard = snapshot.analytics?.dashboard || {};
  const business = snapshot.analytics?.business || {};
  const revenue = business.revenue || {};
  const revenueMetadata = business.metadata || {};
  const revenueCurrency = String(revenueMetadata.revenue_currency || "").trim().toUpperCase();
  const revenueMoneyStatus = String(revenueMetadata.revenue_money_status || "unverified");
  const revenueMinorTotal = Number(revenueMetadata.revenue_minor_total);
  const revenueSuccessCount = Number(revenue.purchase_success_count);
  const revenueWindowDays = Number.isFinite(Number(business.window_days)) ? Number(business.window_days) : 30;
  const revenueAmountReady = Boolean(snapshot.analytics && Number.isSafeInteger(revenueSuccessCount) && revenueSuccessCount > 0 && revenueMoneyStatus === "verified_minor_units" && revenueCurrency && Number.isSafeInteger(revenueMinorTotal));
  const revenueTruth = !snapshot.analytics
    ? "Финансовая аналитика сейчас недоступна. " + PUBLIC_BRAND + " не подставляет вместо неё нули."
    : !Number.isFinite(revenueSuccessCount) || revenueSuccessCount <= 0
      ? "За это окно событий успешной покупки нет. Это не доказывает нулевую выручку вне подключённых событий."
      : revenueMoneyStatus === "mixed_currency"
        ? "В подтверждённых событиях покупки несколько валют. " + PUBLIC_BRAND + " не складывает их в одну фиктивную сумму."
        : !revenueAmountReady
          ? "События покупки есть, но у них нет полного строгого контракта amount_minor + currency. Сумма и средний чек скрыты, чтобы не перепутать рубли с копейками или разные денежные единицы."
          : `Все денежные события этого окна имеют строгую сумму в minor units и одну валюту: ${revenueCurrency}.`;
  const retention = business.retention || {};
  const decisions = business.decisions || {};
  const funnel = business.funnel || {};
  const diagnosis = business.diagnosis || {};
  const memory = snapshot.memory || {};
  const outcome = useMemo(() => goalResult ? goalOutcome(goalResult) : null, [goalResult]);
  const goalStep = Array.isArray(goalResult?.steps) ? goalResult.steps[0] : null;
  const handoffEligible = Boolean(goalResult?.run_id && goalStep?.action === "send_message@v1" && !goalStep?.executed && !goalStep?.verified);
  const nextSteps = useMemo(() => buildIntelligenceNextSteps(diagnosis.reasons || []), [diagnosis.reasons]);

  const runGoal = async (suggestedGoal = "") => {
    const clean = String(suggestedGoal || goal).trim();
    if (!clean || !enabled || !onRunGoal) return;
    if (suggestedGoal) setGoal(clean);
    setGoalBusy(true);
    setGoalError("");
    setGoalResult(null);
    setHandoffError("");
    try {
      const result = await onRunGoal(clean);
      setGoalResult(result);
      await refresh();
    } catch {
      setGoalError("Не удалось разобрать цель. Ничего внешнему сервису не отправлено.");
    } finally {
      setGoalBusy(false);
    }
  };

  const prepareGoalAction = async () => {
    if (!handoffEligible || !onPrepareAction || !goalResult) return;
    setHandoffBusy(true);
    setHandoffError("");
    try {
      await onPrepareAction(goalResult);
    } catch {
      setHandoffError("Не удалось безопасно перенести решение в Центр действий. Ничего не отправлено и approval не создан.");
    } finally {
      setHandoffBusy(false);
    }
  };

  return (
    <section className="panel intelligence-panel" aria-labelledby="business-intelligence-title">
      <div className="panel-title-row intelligence-title-row">
        <div><p className="eyebrow">Анализ и память</p><h2 id="business-intelligence-title">Что происходит и что делать дальше</h2></div>
        <button type="button" className="ghost small" disabled={!enabled || loading} onClick={refresh}>{loading ? "Обновляем…" : "Обновить факты"}</button>
      </div>
      <p className="muted-text">Здесь используются существующие Analytics, Business Memory и DecisionCore {PUBLIC_BRAND}. Отдельной памяти, второй аналитики или обходного исполнителя кабинет не создаёт.</p>

      {loadError ? <div className="error-box inline-error" role="alert">{loadError}</div> : null}
      {snapshot.errors.length ? <div className="intelligence-warning" role="status">Часть данных сейчас недоступна: {snapshot.errors.join(", ")}. Доступные факты показаны ниже.</div> : null}
      {loading && !snapshot.analytics && !snapshot.memory ? <div className="loading-box">Собираем факты из канонических данных бизнеса…</div> : null}

      {marketObservation ? <PublicMarketObservationPanel enabled={enabled} {...marketObservation} /> : null}

      <article className="money-cockpit" aria-labelledby="business-money-title">
        <div className="money-cockpit-head"><div><p className="eyebrow">Деньги</p><h3 id="business-money-title">Денежные факты</h3></div><span>Последние {revenueWindowDays} дней</span></div>
        <p className="muted-text">Здесь только успешные и неуспешные события покупки из существующей Business Analytics. Денежную сумму показываем лишь при строгом amount_minor + currency. Это не банковский баланс и не бухгалтерский P&amp;L.</p>
        <div className="money-metrics" aria-label="Подтверждённые финансовые показатели">
          <div><small>Сумма успешных оплат</small><strong>{revenueAmountReady ? moneyFromMinor(revenueMinorTotal, revenueCurrency) : "—"}</strong><span>{revenueAmountReady ? `строгий minor-unit контракт · ${revenueCurrency}` : "сумма только из строгих minor units одной валюты"}</span></div>
          <div><small>Успешные оплаты</small><strong>{metric(revenue.purchase_success_count)}</strong><span>событий успешной покупки</span></div>
          <div><small>Средний чек</small><strong>{revenueAmountReady ? moneyFromMinor(Math.round(revenueMinorTotal / revenueSuccessCount), revenueCurrency) : "—"}</strong><span>{revenueAmountReady ? "по событиям успешной покупки" : "не считаем без безопасной суммы"}</span></div>
          <div><small>Неуспешные оплаты</small><strong>{metric(revenue.purchase_failed_count)}</strong><span>зафиксированных неуспешных попыток</span></div>
        </div>
        <div className={`money-truth-note ${revenueAmountReady ? "verified" : "caution"}`} role="status"><strong>{revenueAmountReady ? "Сумма проверена по валюте" : "Почему сумма может быть скрыта"}</strong><span>{revenueTruth}</span></div>
        <div className="money-scope-grid">
          <div><strong>Что уже считаем</strong><span>События успешной/неуспешной покупки и денежную сумму — только когда amount_minor и currency однозначны для всего окна.</span></div>
          <div><strong>Что пока не выдаём за факт</strong><span>Возвраты и chargeback этим числом не вычитаются. Остаток на счетах, расходы, налоги, чистую прибыль и долг тоже не показываем без подтверждённого пользовательского источника.</span></div>
        </div>
      </article>

      <div className="intelligence-metrics" aria-label="Ключевые показатели бизнеса">
        <article><small>Состояние</small><strong>{dashboard.overall_state ? humanText(dashboard.overall_state) : "Пока мало данных"}</strong><span>{Number.isFinite(Number(dashboard.overall_score)) ? `${Math.round(Number(dashboard.overall_score) * 100)} / 100` : "—"}</span></article>
        <article><small>Возврат клиентов</small><strong>{percent(retention.retention_ratio)}</strong><span>вернулось: {metric(retention.returning_users)}</span></article>
        <article><small>Исполнение решений</small><strong>{percent(decisions.execution_ratio)}</strong><span>заблокировано: {percent(decisions.blocked_ratio)}</span></article>
        <article><small>Конверсия в покупку</small><strong>{percent(funnel.visitor_to_purchase_rate)}</strong><span>клиентов в событиях: {metric(funnel.visitors)}</span></article>
      </div>

      {nextSteps.length ? <article className="intelligence-next-steps" aria-labelledby="business-next-steps-title">
        <div className="next-steps-heading"><div><p className="eyebrow">Следующие шаги</p><h3 id="business-next-steps-title">Что имеет смысл разобрать сейчас</h3></div><span>{nextSteps.length} по текущим фактам</span></div>
        <p className="muted-text">Шаги появляются только из текущих диагнозов Analytics. Нажатие «Разобрать» передаёт цель существующему DecisionCore в режиме советника; оно не отправляет сообщения, не меняет рекламу и не тратит деньги.</p>
        <div className="next-step-grid">{nextSteps.map((step) => <div className="next-step-card" key={step.reason}>
          <div><small>Почему сейчас</small><strong>{step.title}</strong><p>{step.why}</p></div>
          <div className="next-step-actions"><button type="button" className="primary small" disabled={!enabled || goalBusy} onClick={() => runGoal(step.goal)}>{goalBusy && goal === step.goal ? "Разбираем…" : "Разобрать с DecisionCore"}</button><button type="button" className="ghost small" disabled={!onOpenWorkflow && !onOpenSurface} onClick={() => (onOpenWorkflow ? openNextStepWorkflow(step, readinessFacts || {}, onOpenWorkflow) : onOpenSurface?.(step.surfaceId))}>{step.surfaceLabel}</button></div>
          {onOpenWorkflow ? <span className={`status-pill readiness-${nextStepReadiness(step, readinessFacts || {}).state}`}>{nextStepReadiness(step, readinessFacts || {}).label}</span> : null}
        </div>)}</div>
      </article> : null}

      {AD_CABINET_REFRESH_ENABLED && onLoadAdCabinet ? <section className="intelligence-card" aria-labelledby="ad-cabinet-title">
        <h3 id="ad-cabinet-title">Яндекс Директ · чтение кабинета</h3>
        <p>Только чтение через существующий исполнитель. Публикация и расход средств запрещены.</p>
        <button type="button" disabled={!enabled || adBusy} className="ghost small"
          onClick={refreshAdCabinet}>{adBusy ? "Чтение…" : "Обновить из кабинета"}</button>
        {adError ? <p role="alert" className="error-box">{adError}</p> : null}
        {adCabinet ? <div role="status">
          <small>{adCabinet.status === "synced" ? "Последнее чтение: " + adCabinet.synced_at :
            adCabinet.status === "access_error" ? adCabinet.error : "Кабинет ещё не синхронизирован."}</small>
          {adCabinet.campaigns.map((row) => <p key={row.campaign_id}>
            {row.name || row.campaign_id} · {row.state} · {row.status}</p>)}
        </div> : null}
      </section> : null}
      <div className="intelligence-columns">
        <article className="intelligence-card">
          <h3>Что видно по фактам</h3>
          <PatternList title="Риски" items={(diagnosis.reasons || []).filter((item) => item !== "no_major_issues_detected").map((item) => humanText(item, REASON_COPY))} empty="По доступным данным выраженных рисков пока нет." />
          <PatternList title="Хорошие сигналы" items={(diagnosis.highlights || []).map((item) => humanText(item, HIGHLIGHT_COPY))} empty="Нужно больше реальных событий, чтобы выделить устойчивые сильные стороны." />
        </article>

        <article className="intelligence-card">
          <h3>Что {PUBLIC_BRAND} помнит</h3>
          <div className="memory-summary"><span><strong>{metric(memory.total_runs)}</strong><small>запусков</small></span><span><strong>{metric(memory.completed_runs)}</strong><small>завершено</small></span><span><strong>{metric(memory.failed_runs)}</strong><small>неудачных</small></span></div>
          <PatternList title="Повторяющиеся успехи" items={memory.recurring_wins || []} empty="Устойчивые успешные шаблоны ещё не накоплены." />
          <PatternList title="Повторяющиеся проблемы" items={memory.recurring_failures || []} empty="Повторяющиеся проблемы пока не обнаружены." />
          {snapshot.recentRuns.length ? <details><summary>Последние решения · {snapshot.recentRuns.length}</summary><div className="recent-runs">{snapshot.recentRuns.map((run, index) => <div key={String(run.run_id || run.id || index)}><strong>{String(run.goal || run.objective || `Запуск ${index + 1}`)}</strong><small>{humanText(run.stop_reason || run.status || "сохранён")}</small></div>)}</div></details> : null}
        </article>
      </div>

      <article className="intelligence-goal-card">
        <div><p className="eyebrow">DecisionCore</p><h3>Дайте системе цель обычными словами</h3><p>{PUBLIC_BRAND} разберёт один следующий шаг в режиме анализа и плана. Эта кнопка не выполняет внешние действия.</p></div>
        <label>Что вы хотите улучшить?<textarea value={goal} onChange={(event) => setGoal(event.target.value)} placeholder="Например: увеличить повторные продажи без роста рекламного бюджета" /></label>
        <div className="navigation-row"><button type="button" className="primary" disabled={!enabled || goalBusy || !goal.trim()} onClick={runGoal}>{goalBusy ? "Разбираем цель…" : "Разобрать цель"}</button><small className="helper-text">Эта кнопка не выполняет внешние действия.</small></div>
        {goalError ? <div className="error-box inline-error" role="alert">{goalError}</div> : null}
        {outcome ? <div className={`goal-outcome ${outcome.kind}`} role="status"><strong>{outcome.title}</strong><p>{outcome.text}</p>{goalStep?.action ? <small>Следующий шаг: {humanText(goalStep.action)}</small> : null}{handoffEligible ? <div className="goal-handoff"><button type="button" className="primary small" disabled={handoffBusy || !onPrepareAction} onClick={prepareGoalAction}>{handoffBusy ? "Проверяем решение…" : "Передать как черновик в Центр действий"}</button><small>{PUBLIC_BRAND} сначала сверит run/decision/action с серверным ledger. Отправки и approval на этом шаге нет.</small></div> : null}{handoffError ? <div className="error-box inline-error" role="alert">{handoffError}</div> : null}<details><summary>Техническое доказательство решения</summary><pre>{JSON.stringify(goalResult, null, 2)}</pre></details></div> : null}
      </article>
    </section>
  );
}

// P2-38: owner start dashboard. Only facts the workspace already proved: inbound messages from the
// communications journal, purchase events from Business Analytics (amount only under the strict
// minor-unit contract), AI token spend from the single budget owner, open approvals and channel
// failures. Unknown values are shown as unknown, never as zero. Presentation only: no execution.
export function OwnerStartDashboard({ enabled, onLoad, inquiries, pendingApprovals, channelErrors, channelsNeedingAction, onOpenStep, onSyncAdSpend }) {
  const [facts, setFacts] = useState({ analytics: null, aiBudget: null });
  const [syncNote, setSyncNote] = useState("");
  const [syncBusy, setSyncBusy] = useState(false);
  const [readRevision, setReadRevision] = useState(0);
  const scopeGeneration = useRef(0);
  useEffect(() => { scopeGeneration.current++; setSyncBusy(false); setSyncNote(""); return () => { scopeGeneration.current++; }; }, [enabled, onLoad]);
  const [loading, setLoading] = useState(Boolean(enabled));
  useEffect(() => {
    let cancelled = false;
    if (!enabled || !onLoad) { setLoading(false); return undefined; }
    setLoading(true);
    Promise.resolve(onLoad(readRevision === 0)).then((next) => { if (!cancelled) setFacts({ analytics: next?.analytics || null, aiBudget: next?.aiBudget || null, adSpend: next?.adSpend || null, lessons: next?.lessons || null }); })
      .catch(() => { if (!cancelled) setFacts({ analytics: null, aiBudget: null }); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [enabled, onLoad, readRevision]);
  const business = facts.analytics?.business || {};
  const revenue = business.revenue || {};
  const meta = business.metadata || {};
  const currency = String(meta.revenue_currency || "").trim().toUpperCase();
  const successCount = Number(revenue.purchase_success_count);
  const amountReady = Number.isSafeInteger(successCount) && successCount > 0 && meta.revenue_money_status === "verified_minor_units" && currency && Number.isSafeInteger(Number(meta.revenue_minor_total));
  const today = Array.isArray(facts.aiBudget?.periods) ? facts.aiBudget.periods.find((row) => row.period === "day") : null;
  const nextStep = buildIntelligenceNextSteps(business.diagnosis?.reasons || [])[0] || null;
  // P3-38: ad spend only from cabinet readouts recorded by the executor; owner-entered numbers are never shown here.
  const adSpend = ["confirmed", "incomplete"].includes(facts.adSpend?.status) ? facts.adSpend : null;
  const adSpendText = adSpend ? Object.entries(adSpend.totals_minor || {}).map(([cur, minor]) => moneyFromMinor(Number(minor), cur)).join(" + ") : "";
  const syncAdSpend = async () => {
    if (!onSyncAdSpend || !facts.adSpend?.sync_action || syncBusy) return;
    const generation = scopeGeneration.current;
    setSyncBusy(true);
    try {
      const outcome = await onSyncAdSpend(facts.adSpend.sync_action);
      if (generation !== scopeGeneration.current) return;
      const status = String(outcome?.status || "").toLowerCase();
      setSyncNote(["accepted", "queued", "ok"].includes(status) || outcome?.ok === true
        ? "Запрос принят. Расход подтверждает только сохранённый ответ кабинета." : "Кабинет не ответил подтверждёнными данными.");
      setReadRevision(value => value + 1);
    } catch {
      if (generation === scopeGeneration.current) setSyncNote("Не удалось запросить кабинет.");
    } finally {
      if (generation === scopeGeneration.current) setSyncBusy(false);
    }
  };
  const known = (value) => (value === null || value === undefined || !Number.isFinite(Number(value)) ? "—" : metric(value));
  return (
    <section className="panel owner-start-panel" aria-labelledby="owner-start-title">
      <div className="panel-title-row"><div><p className="eyebrow">Главная</p><h2 id="owner-start-title">Сводка владельца</h2></div><span className="privacy-badge">{loading ? "Обновляем…" : "Только подтверждённые факты"}</span></div>
      <div className="sales-metrics owner-start-metrics">
        <article><small>Новые обращения</small><strong>{known(inquiries)}</strong><span>{inquiries === null || inquiries === undefined ? "центр сообщений выключен или недоступен" : "входящие из журнала сообщений"}</span></article>
        <article><small>Продажи</small><strong>{known(revenue.purchase_success_count)}</strong><span>{amountReady ? moneyFromMinor(Number(meta.revenue_minor_total), currency) : "сумма только при строгих minor units"}</span></article>
        <article><small>Расходы</small><strong>{today && Number.isFinite(Number(today.spent_tokens)) ? `${metric(today.spent_tokens)} ток.` : "—"}</strong><span>{today ? "ИИ сегодня; рекламный расход без подтверждённого источника не показываем" : "нет подтверждённого источника расходов"}</span></article>
        {facts.adSpend ? <article><small>Реклама (из кабинета)</small><strong>{adSpendText || "—"}</strong>
          <span>{adSpend?.status === "incomplete" ? "Неполные данные: показан только последний подтверждённый расход; требуется сверка" : adSpend ? `${adSpend.date_from} — ${adSpend.date_to}, кампаний: ${adSpend.campaigns}` : "нет подтверждённых данных кабинета"}</span>
          {facts.adSpend.sync_action ? <button type="button" className="ghost small" disabled={syncBusy} onClick={syncAdSpend}>Обновить из кабинета</button> : null}
          <button type="button" className="ghost small" disabled={loading} onClick={() => setReadRevision(value => value + 1)}>Перечитать подтверждённые расходы</button>
          {syncNote ? <span role="status">{syncNote}</span> : null}</article> : null}
        {facts.lessons ? <article><small>Пройдено уроков</small><strong>{known(facts.lessons.lessons_completed)}</strong>
          <span>учеников: {known(facts.lessons.learners)} · по каноническим событиям</span></article> : null}
        <article><small>Ждут подтверждения</small><strong>{known(pendingApprovals)}</strong><span>решения владельца</span></article>
        <article><small>Ошибки каналов</small><strong>{known(channelErrors)}</strong><span>{channelsNeedingAction ? `требуют действия: ${channelsNeedingAction}` : "по ответам провайдеров"}</span></article>
      </div>
      <div className="owner-start-next" role="status"><strong>Следующее действие</strong>{nextStep ? <><span>{nextStep.title}. {nextStep.why}</span><button type="button" className="primary small" disabled={!onOpenStep} onClick={() => onOpenStep?.(nextStep)}>{nextStep.surfaceLabel}</button></> : <span>По текущим фактам срочных действий нет. Рекомендации появятся только из диагнозов аналитики.</span>}</div>
    </section>
  );
}
