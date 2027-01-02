import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { responseMatchesOwnerScope } from "./initialOwnerReads.js";
import { DeferredOwnerDisclosure } from "./DeferredWorkspacePanel.jsx";
import {validateLearningCatalog,validateLearningReview,conversionOutcome} from "./learningReviewEvidence.js";

const OwnerControlScope = createContext(null);

// Owner control sections (P1-27, 29, 32, 35, 36). Each one reads a default-OFF
// backend view, requested only after the owner opens that control. A disabled
// or denied view never exposes data, and the control reports unavailability.
// Nothing here decides or executes on its own: changes go through the existing
// canonical endpoints (action pipeline, approvals API).

function newKey(prefix) {
  const nonce = new Uint8Array(16);
  crypto.getRandomValues(nonce);
  return prefix + "-" + Array.from(nonce, (v) => v.toString(16).padStart(2, "0")).join("");
}

function useGatedView(url, headers, getJson, initialGetJson = getJson) {
  const { active, tenantId, businessId } = useContext(OwnerControlScope);
  const [view, setView] = useState(null);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const currentActive = useRef(active);
  currentActive.current = active;
  const reload = useCallback(async (initial = false) => {
    if (!active || !currentActive.current || !headers["X-API-Key"]) return;
    const seq = ++generation.current;
    const current = () => seq === generation.current && currentActive.current;
    try {
      const result = await (initial === true ? initialGetJson : getJson)(url, headers);
      if (!current()) return;
      if (!responseMatchesOwnerScope(result, tenantId, businessId, false)) throw Error("owner_scope_mismatch");
      setView(result);
      setError("");
    } catch (reason) {
      if (!current()) return;
      setView(null);
      setError(reason.httpStatus === 404 ? "Раздел недоступен для текущего кабинета." : "Не удалось загрузить данные текущего кабинета.");
    }
  }, [url, headers, getJson, initialGetJson, active, tenantId, businessId]);
  useEffect(() => {
    currentActive.current = active;
    if (active) void reload(true);
    else { setView(null); setError(""); }
    return () => { currentActive.current = false; generation.current++; };
  }, [reload, active]);
  return [view, error, reload];
}

function AccountReview({ baseApi, headers, getJson, postJson }) {
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const requestId = useRef("");
  const [review, setReview] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { generation.current++; requestId.current = ""; setReview(null); setBusy(false); setPlan(null); setError(""); }, [headers, source, target]);
  const preview = async (e) => {
    e.preventDefault();
    const id = ++generation.current;
    requestId.current = ""; setReview(null); setBusy(false); setPlan(null); setError("");
    try {
      const pair = new URLSearchParams({ source_user_id: source.trim(), target_user_id: target.trim() });
      const response = await getJson(`${baseApi}/business-workspace/team/account-consolidation?${pair}`, headers);
      if (id === generation.current) setPlan(response);
    } catch {
      if (id === generation.current) setError("Проверка недоступна: необходимы действующий бизнес, подтверждённое право владельца и два действующих сотрудника.");
    }
  };
  const reviewAction = async (action) => {
    if (busy) return;
    const id = generation.current;
    requestId.current ||= newKey("review").split("-")[1];
    setBusy(true); setError("");
    try {
      const result = await postJson(`${baseApi}/business-workspace/team/account-consolidation/review`, {
        action, review_id: requestId.current,
        ...(action === "request" ? { source_user_id: plan.source_user_id, target_user_id: plan.target_user_id, preview_fingerprint: plan.preview_fingerprint } : {})
      }, headers);
      if (id === generation.current) setReview(result);
    } catch {
      if (id === generation.current) {
        setReview(previous => previous ? {...previous, review_valid: false, confirmed_account_ids: []} : null);
        setError("Не удалось проверить подтверждения. Обновите предварительную проверку, если роли изменились.");
      }
    } finally { if (id === generation.current) setBusy(false); }
  };
  return <form onSubmit={preview}>
    <h3>Проверка объединения аккаунтов сотрудников</h3>
    <p>Только предварительный анализ ролей. Аккаунты, клиенты и доступы не изменяются.</p>
    <label>Исходный ID<input value={source} inputMode="numeric" onChange={e => setSource(e.target.value)} required /></label>
    <label>Целевой ID<input value={target} inputMode="numeric" onChange={e => setTarget(e.target.value)} required /></label>
    <button className="ghost" type="submit">Проверить последствия</button>
    {error && <p role="alert">{error}</p>}
    {plan && <div role="status"><p>Исходные роли: {plan.source_roles.join(", ")}</p>
      <p>Целевые роли: {plan.target_roles.join(", ")}</p>
      <p>Дополнительные роли: {plan.proposed_role_expansion.join(", ") || "нет"}</p>
      <p>Объединение запрещено: необходимы доказательство принадлежности обоих аккаунтов одному человеку и полномочия платформы.</p>
      {plan.blockers.includes("dependent_record_migration_unverified") && <p>Проверка переноса клиентов, заказов и других зависимых записей не подтверждена. Никакие записи не будут перенесены.</p>}
      {plan.blockers.includes("nonlocal_access_requires_platform_review") && <p>Необходимо отдельное рассмотрение доступов за пределами бизнеса.</p>}
      {!review && <button type="button" disabled={busy} onClick={() => reviewAction("request")}>Запросить подтверждения двух аккаунтов</button>}
      {review && <section aria-label="Подтверждения аккаунтов">
        <p>Код проверки (15 минут): <code>{review.review_id}</code></p>
        <p>Каждый участник отправляет <code>/accountreview {review.review_id}</code> из своего личного чата с основным ботом Telegram. Если основной бот обслуживает другой кабинет, используйте <a href="?account_review=1" target="_blank" rel="noopener noreferrer">личное подтверждение</a> со своим ранее выданным ключом. Никому не передавайте ключ доступа.</p>
        <p>{review.review_valid ? `Подтверждено: ${review.confirmed_account_ids.length} из 2` : review.withdrawn_account_ids?.length ? "Участник отозвал подтверждение. Нужна новая проверка." : "Проверка устарела. Нужна новая."}</p>
        <p>Подтверждения доступа не доказывают, что аккаунты принадлежат одному человеку. Объединение не выполняется.</p>
        <button type="button" disabled={busy} onClick={() => reviewAction("status")}>Обновить подтверждения</button>
      </section>}
    </div>}
  </form>;
}

function TeamSection({ baseApi, headers, getJson, postJson }) {
  const [view, error, reload] = useGatedView(`${baseApi}/business-workspace/team`, headers, getJson);
  const [target, setTarget] = useState("");
  const [role, setRole] = useState("operator");
  const [result, setResult] = useState("");
  const pending = useRef(null);
  const sending = useRef(false);
  const change = async (userId, roleName, enabled) => {
    if (sending.current || !/^\d+$/.test(String(userId))) { setResult("Укажите числовой ID сотрудника."); return; }
    sending.current = true;
    const signature = `${view.tenant_id}:${view.business_id}:${userId}:${roleName}:${enabled}`;
    if (!pending.current || pending.current.signature !== signature) pending.current = { signature, key: newKey("role") };
    try {
      const outcome = await postJson(`${baseApi}${view.change_endpoint}`, {
        action_type: view.change_actions.role,
        payload: { tenant_id: view.tenant_id, business_id: view.business_id, admin_id: view.actor_id, target_user_id: String(userId), role: roleName, enabled },
      }, { ...headers, "X-Idempotency-Key": pending.current.key, "X-Action-ID": pending.current.key });
      const status = String(outcome?.status || "").toLowerCase();
      setResult(status === "ok" ? "Готово: роль изменена." : `Отправлено на подтверждение или отклонено: ${outcome?.reason || status}`);
      pending.current = null;
      await reload();
    } catch (reason) {
      setResult("Результат неизвестен: " + reason.message + ". Повтор использует тот же ключ операции.");
    } finally { sending.current = false; }
  };
  return (
    <section className="panel" aria-labelledby="team-roles-title">
      <div className="panel-title-row"><div><p className="eyebrow">Доступы</p><h2 id="team-roles-title">Команда и роли</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : !view ? <p role="status">Проверяем доступ и загружаем данные…</p> : null}
      {view ? <>
        <p className="muted-text">Изменения проходят через единый контур действий и требуют подтверждения.</p>
        {view.staff.length ? <ul className="staff-cards">{view.staff.map((row) => (
          <li key={row.user_id}><strong>{row.user_id}</strong> — {row.effective_role}
            <div className="muted-text">Права ролей этого бизнеса: {row.permissions.join(", ")}</div>
            {row.roles.map((r) => <button type="button" key={r} className="ghost" onClick={() => change(row.user_id, r, false)}>Отозвать «{r}»</button>)}
          </li>))}</ul> : <p className="muted-text">Сотрудников с ролями пока нет.</p>}
        <form onSubmit={(e) => { e.preventDefault(); change(target.trim(), role, true); }}>
          <label>ID сотрудника (Telegram)<input value={target} inputMode="numeric" onChange={(e) => setTarget(e.target.value)} /></label>
          <label>Роль<select value={role} onChange={(e) => setRole(e.target.value)}>
            {view.grantable_roles.map((r) => <option key={r} value={r}>{r}</option>)}</select></label>
          <button type="submit" className="primary">Назначить роль</button>
        </form>
        {result ? <p role="status">{result}</p> : null}
        <AccountReview baseApi={baseApi} headers={headers} getJson={getJson} postJson={postJson} />
      </> : null}
    </section>
  );
}

const CHANGE_STATUS = { applied: "применено", rejected: "отклонено", pending: "ждёт подтверждения" };

function TariffHistorySection({ baseApi, headers, getJson }) {
  const [view, error, reload] = useGatedView(`${baseApi}/business-workspace/tariff-history`, headers, getJson);
  return (
    <section className="panel" aria-labelledby="tariff-history-title">
      <div className="panel-title-row"><div><p className="eyebrow">Тарифы</p><h2 id="tariff-history-title">История тарифов</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : !view ? <p role="status">Проверяем доступ и загружаем данные…</p> : null}
      {view && view.changes.length ? (
        <table><thead><tr><th>Тариф</th><th>Цена</th><th>Статус</th><th>Автор</th><th>Решение</th><th>Версия</th></tr></thead>
          <tbody>{view.changes.map((r) => (
            <tr key={r.request_id}><td>#{r.plan_id}</td><td>{r.old_price != null ? `${r.old_price} → ` : "→ "}{r.new_price} ₽</td>
              <td>{CHANGE_STATUS[r.status] || r.status}</td><td>{r.requested_by || "—"}</td><td>{r.decided_by || "—"}</td><td>{r.version || "—"}</td></tr>))}
          </tbody></table>
      ) : view ? <p className="muted-text">Изменений цен пока не было.</p> : null}
    </section>
  );
}

const PERIOD_TITLE = { day: "Сегодня", week: "Неделя", month: "Месяц" };
const LLM_ERROR_TITLE = { llm_failed: "Ошибки провайдера", llm_budget_blocked: "Остановлено бюджетом", llm_skipped: "Пропущено (лимиты)", llm_circuit_open: "Провайдер отключён (circuit)" };
const fmt = (n) => (n == null ? "нет данных" : Number(n).toLocaleString("ru-RU"));

function AiBudgetSection({ baseApi, headers, getJson, initialGetJson }) {
  const [view, error, reload] = useGatedView(`${baseApi}/business-workspace/ai-budget`, headers, getJson, initialGetJson);
  return (
    <section className="panel" aria-labelledby="ai-budget-title">
      <div className="panel-title-row"><div><p className="eyebrow">ИИ</p><h2 id="ai-budget-title">Расходы и лимиты ИИ</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : !view ? <p role="status">Проверяем доступ и загружаем данные…</p> : null}
      {view ? (<>
        {view.available === false ? <p role="alert" className="error-box inline-error">Часть данных о расходах недоступна. Остаток не подтверждён для периодов с неполными данными.</p> : null}
        <table><thead><tr><th>Период</th><th>Израсходовано</th><th>В резерве</th><th>Лимит компании</th><th>Лимит на сотрудника</th><th>Осталось</th></tr></thead>
          <tbody>{(view.periods || []).map((p) => (
            <tr key={p.period}><td>{PERIOD_TITLE[p.period] || p.period}</td><td>{fmt(p.spent_tokens)}</td><td>{fmt(p.reserved_tokens)}</td>
              <td>{fmt(p.tenant_cap)}</td><td>{fmt(p.user_cap)}</td><td>{fmt(p.remaining_tokens)}{p.used_pct != null ? ` (${p.used_pct}% лимита занято)` : ""}</td></tr>))}
          </tbody></table>
        {(view.periods || []).length < 2 ? <p className="muted-text">Недельный и месячный лимиты не настроены.</p> : null}
        <p className="muted-text">Единица — токены, лимит общий для компании. В резерве сегодня (запросы в работе): {fmt(view.reserved_tokens)}. Вызовов сегодня: {fmt(view.calls_today)}.</p>
        <ul>{Object.entries(view.errors_today || {}).map(([k, v]) => <li key={k}>{LLM_ERROR_TITLE[k] || k}: {v}</li>)}</ul>
        {(view.recent_errors || []).length ? (
          <table><thead><tr><th>Когда</th><th>Что</th><th>Провайдер</th><th>Причина</th></tr></thead>
            <tbody>{view.recent_errors.map((e, i) => <tr key={i}><td>{e.at}</td><td>{LLM_ERROR_TITLE[e.type] || e.type}</td><td>{e.provider || "—"}</td><td>{e.reason || "—"}</td></tr>)}</tbody></table>
        ) : null}
      </>) : null}
    </section>
  );
}

const RISK_TITLE = { high: "высокий", medium: "средний", low: "низкий", unknown: "не оценён" };
const CATEGORY_TITLE = { outbound: "Сообщение клиенту", publication: "Публикация", budget_change: "Изменение бюджета", strategic_change: "Изменение стратегии", rollback: "Откат", execution: "Действие", internal_write: "Внутреннее изменение", safe_read: "Чтение" };
const when = (iso) => (iso ? new Date(iso).toLocaleString("ru-RU") : "без срока");

function DecisionInboxSection({ baseApi, headers, getJson, postJson, businessId }) {
  const url = `${baseApi}/control-plane/approvals/owner-inbox?business_id=${encodeURIComponent(businessId || "")}`;
  const [view, error, reload] = useGatedView(url, headers, getJson);
  const [result, setResult] = useState({});
  const busy = useRef("");
  const decide = async (card, approve) => {
    if (busy.current) return;
    busy.current = card.approval_id;
    const rationale = `${approve ? "Владелец подтвердил" : "Владелец отклонил"} в разделе «Требуют моего решения». [owner-correlation:${newKey("inbox")}]`;
    try {
      const res = await postJson(`${baseApi}/control-plane/approvals/${encodeURIComponent(card.approval_id)}/decide`, { outcome: approve ? "approve" : "reject", rationale }, headers);
      const status = res?.status || res?.record?.status || "принято";
      setResult((prev) => ({ ...prev, [card.approval_id]: `${approve ? "Подтверждено" : "Отклонено"}: ${status}` }));
    } catch (reason) {
      setResult((prev) => ({ ...prev, [card.approval_id]: `Не удалось: ${reason.message}` }));
    } finally {
      busy.current = "";
      reload();
    }
  };
  return (
    <section className="panel" aria-labelledby="decision-inbox-title">
      <div className="panel-title-row"><div><p className="eyebrow">Подтверждения</p><h2 id="decision-inbox-title">Требуют моего решения</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : !view ? <p role="status">Проверяем доступ и загружаем данные…</p> : null}
      {view && view.cards.length ? view.cards.map((card) => (
        <article className="approval-card" key={card.approval_id}>
          <div className="approval-card-head"><div><strong>{CATEGORY_TITLE[card.category] || card.action_name}</strong>
            <small>Получатель: {card.recipient || "—"}{card.provider_key ? ` · канал ${card.provider_key}` : ""}</small></div>
            <span>Риск: {RISK_TITLE[card.risk] || card.risk}{card.dual_control ? " · нужны два подтверждения" : ""}</span></div>
          <p>{card.reason || card.action_name}</p>
          <small className="helper-text">Стоимость: {card.cost_minor ? `${(card.cost_minor / 100).toLocaleString("ru-RU")} ₽` : "без затрат"} · Срок решения: {when(card.expires_at)} · Действие: {card.action_name}</small>
          {card.is_message_send
            ? <small className="helper-text">Сообщение подтверждается в разделе «Действия» выше — там же возобновляется сохранённая отправка.</small>
            : <div className="navigation-row"><button type="button" className="ghost" onClick={() => decide(card, false)}>Отменить</button>
                <button type="button" className="primary" onClick={() => decide(card, true)}>Подтвердить</button></div>}
          {result[card.approval_id] ? <p role="status">{result[card.approval_id]}</p> : null}
        </article>)) : view ? <p className="muted-text">Сейчас ничего не ждёт вашего решения.</p> : null}
      {Object.keys(result).length && view && !view.cards.length ? <ul>{Object.values(result).map((r, i) => <li key={i}>{r}</li>)}</ul> : null}
    </section>
  );
}

const RECOVERY_TITLE = {
  uncertain: ["Результат не подтверждён", "Провайдер не дал однозначного ответа. Не отправляйте повторно вслепую."],
  terminally_rejected: ["Окончательно отклонено", "Провайдер отказал. Повтор не поможет: исправьте подключение или условия."],
  cancelled: ["Отменено", "Действие отменено и не выполнялось."],
  recovered: ["Восстановлено", "Выполнено после повторных попыток."],
};
const RECOVERY_ACTION = {
  check_provider: "проверить в кабинете провайдера",
  resume_saved_approval: "возобновить сохранённое подтверждение в разделе «Действия»",
  prepare_new_action: "подготовить новое действие",
  fix_connection: "исправить подключение канала",
};

function RecoverySection({ baseApi, headers, getJson }) {
  const [view, error, reload] = useGatedView(`${baseApi}/business-workspace/recovery`, headers, getJson);
  const order = ["uncertain", "terminally_rejected", "cancelled", "recovered"];
  const total = view ? order.reduce((n, k) => n + ((view.groups || {})[k] || []).length, 0) : 0;
  return (
    <section className="panel" aria-labelledby="recovery-title">
      <div className="panel-title-row"><div><p className="eyebrow">Надёжность</p><h2 id="recovery-title">Восстановление действий</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : !view ? <p role="status">Проверяем доступ и загружаем данные…</p> : null}
      {view && (view.unavailable_providers || []).length ? <p role="alert" className="error-box inline-error">Нет данных по каналам: {view.unavailable_providers.join(", ")}</p> : null}
      {view && total ? order.filter((k) => ((view.groups || {})[k] || []).length).map((k) => (
        <div key={k}>
          <h3>{RECOVERY_TITLE[k][0]} · {view.groups[k].length}</h3>
          <p className="muted-text">{RECOVERY_TITLE[k][1]}</p>
          <table><thead><tr><th>Канал</th><th>Операция</th><th>Статус</th><th>Попыток</th><th>Когда</th><th>Что можно сделать</th></tr></thead>
            <tbody>{view.groups[k].map((r, i) => (
              <tr key={`${r.job_id || i}`}><td>{r.provider_key}</td><td>{r.operation || "—"}</td><td>{r.status || "—"}{r.error ? ` (${r.error})` : ""}</td>
                <td>{r.attempts ?? "—"}</td><td>{r.at || "—"}</td><td>{(r.allowed_actions || []).map((a) => RECOVERY_ACTION[a] || a).join("; ") || "ничего не требуется"}</td></tr>))}
            </tbody></table>
        </div>)) : view ? <p className="muted-text">Нет действий, требующих восстановления.</p> : null}
      {view ? <small className="helper-text">Очередь входящих Telegram с ошибками (dead-letter) видит и возвращает в работу только оператор платформы.</small> : null}
    </section>
  );
}

function LearningReviewSection({ baseApi, headers, getJson }) {
  const {active,tenantId,businessId}=useContext(OwnerControlScope);
  const [catalog, catalogError, reloadCatalog] = useGatedView(`${baseApi}/business-workspace/learning-experiments`, headers, getJson);
  const records=active&&validateLearningCatalog(catalog,tenantId,businessId);
  const [experimentId, setExperimentId] = useState("");
  const [metricKey, setMetricKey] = useState("");
  const selected = (records || []).find(item => item.experiment_id === experimentId);
  const [review, setReview] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const generation=useRef(0),activeNow=useRef(active),inflight=useRef(false);
  activeNow.current=active;
  const clear=()=>{++generation.current;inflight.current=false;setReview(null);setBusy(false);setError("");};
  useEffect(()=>{
    clear();setExperimentId("");setMetricKey("");
    return()=>{++generation.current;inflight.current=false;};
  },[active,headers,tenantId,businessId,catalog]);
  const visibleReview=active&&records&&review?.catalog===catalog&&review?.auth===headers&&review?.subject.experiment_id===experimentId&&review?.subject.metric_key===metricKey?review.value:null;
  const outcome=conversionOutcome(visibleReview);
  const formatPct=value=>(value*100).toLocaleString("ru-RU",{maximumFractionDigits:2});
  const submit = async (event, recheck = false) => {
    event.preventDefault();
    if (!active||!activeNow.current||inflight.current||!selected||!selected.metrics.includes(metricKey)) return;
    const fingerprint = recheck ? visibleReview?.evidence_fingerprint : "";
    if(recheck&&!fingerprint)return;
    const subject={policy_id:selected.policy_id,subject_id:selected.subject_id,experiment_id:experimentId,metric_key:metricKey};
    const epoch=++generation.current;inflight.current=true;
    const current=()=>epoch===generation.current&&activeNow.current;
    setBusy(true);setReview(null);setError("");
    try {
      const query=new URLSearchParams(subject);
      if(fingerprint)query.set("expected_evidence",fingerprint);
      const response=await getJson(`${baseApi}/business-workspace/learning-review?${query}`,headers);
      if(!current())return;
      const verified=validateLearningReview(response,tenantId,businessId,subject,fingerprint);
      if(!verified)throw Error("unverified_learning_evidence");
      setReview({value:verified,catalog,auth:headers,subject});
    } catch { if(current())setError("Доказательство не подтверждено. Повторите проверку выбранного эксперимента."); }
    finally {if(current()){inflight.current=false;setBusy(false);}}
  };
  return <section className="panel" aria-labelledby="learning-review-title">
    <h2 id="learning-review-title">Обучение на результатах экспериментов</h2>
    <p className="muted-text">Только анализ сохранённых результатов. Эта форма не изменяет политики и не создаёт разрешение на развёртывание.</p>
    <form onSubmit={submit}>
      {catalogError ? <p role="alert">{catalogError}</p> : !catalog||!active ? <p role="status">Проверяем доступ и загружаем данные…</p> :
        !records?<p role="alert">Реестр экспериментов не подтверждён для текущего бизнеса.</p>:null}
      <button type="button" className="ghost" disabled={busy||!active} onClick={() => {clear();setExperimentId("");setMetricKey("");reloadCatalog();}}>Обновить эксперименты</button>
      <label>Эксперимент<select required value={experimentId} disabled={busy||!records} onChange={event => {clear();setExperimentId(event.target.value);setMetricKey("");}}>
        <option value="">Выберите эксперимент</option>{(records||[]).map(item=><option key={item.experiment_id} value={item.experiment_id}>{item.name} · {item.policy_id}</option>)}
      </select></label>
      <label>Метрика<select required value={metricKey} disabled={busy||!selected} onChange={event=>{clear();setMetricKey(event.target.value);}}>
        <option value="">Выберите метрику</option>{(selected?.metrics||[]).map(metric=><option key={metric} value={metric}>{metric}</option>)}
      </select></label>
      {selected&&<p>Политика: {selected.policy_id} · субъект: {selected.subject_id}</p>}
      <button type="submit" className="primary" disabled={busy||!selected||!selected.metrics.includes(metricKey)}>{busy?"Проверка…":"Проверить эксперимент"}</button>
    </form>
    {error&&active&&<p role="alert">{error}</p>}
    {visibleReview&&<div role="status">
      <strong>{visibleReview.status==="review_candidate"?"Кандидат на рассмотрение":visibleReview.status==="hold"?"Изменение не рекомендовано":visibleReview.status==="stale_evidence"?"Доказательство устарело":"Недостаточно доказательств"}</strong>
      {visibleReview.result_id&&outcome&&<dl>
        <dt>Эксперимент</dt><dd>{visibleReview.experiment_id}</dd><dt>Метрика</dt><dd>{visibleReview.metric_key}</dd>
        <dt>Доказательство</dt><dd>{visibleReview.result_id}</dd>
        <dt>Конверсии контрольной группы</dt><dd>{visibleReview.control_conversions} из {visibleReview.control_exposures} ({formatPct(outcome.control)}%)</dd>
        <dt>Конверсии экспериментальной группы</dt><dd>{visibleReview.treatment_conversions} из {visibleReview.treatment_exposures} ({formatPct(outcome.treatment)}%)</dd>
        <dt>Абсолютное изменение</dt><dd>{formatPct(outcome.absolute)} п.п.</dd>
        <dt>Относительное изменение</dt><dd>{outcome.relative===null?"Относительное изменение не определено: исходная частота равна нулю.":`${formatPct(outcome.relative)}%`}</dd>
        <dt>Оценка алгоритма (uplift)</dt><dd>{visibleReview.uplift}{outcome.relative===null?" — при нулевой исходной частоте это не относительный прирост.":""}</dd><dt>p-value</dt><dd>{visibleReview.p_value}</dd>
        <dt>Риск</dt><dd>{visibleReview.risk_level}</dd><dt>Рекомендация эксперимента (не разрешение)</dt><dd>{visibleReview.rollout_decision}</dd>
      </dl>}
      {outcome&&<p>Показаны агрегаты сохранённого эксперимента. Это не подтверждённые PSP продажи, не доказанная рекламная атрибуция и не разрешение на передачу конверсий.</p>}
      <p>{visibleReview.reason||(visibleReview.reasons||[]).join("; ")}</p>
      {visibleReview.evidence_fingerprint&&<button type="button" className="ghost" disabled={busy} onClick={event=>submit(event,true)}>Повторно проверить доказательство</button>}
      <p>Развёртывание не авторизовано. Глобальные политики требуют полномочий платформы, а не отдельного бизнеса.</p>
    </div>}
  </section>;
}

export function OwnerControlWorkspace({ baseApi, headers, getJson, initialGetJson = getJson, postJson, tenantId, businessId, active = true }) {
  const ownerKey = headers["X-API-Key"];
  if (!ownerKey || !tenantId || !businessId) return null;
  return <OwnerControlScope.Provider value={{ active, tenantId, businessId }}>
    <section key={JSON.stringify([baseApi, tenantId, businessId, ownerKey])} className="panel" aria-labelledby="owner-controls-title">
      <h2 id="owner-controls-title">Управление и диагностика кабинета</h2>
      <p className="muted-text">Откройте нужный раздел. Данные и права доступа проверяются сервером.</p>
      <DeferredOwnerDisclosure label="Открыть решения владельца">
        <DecisionInboxSection baseApi={baseApi} headers={headers} getJson={getJson} postJson={postJson} businessId={businessId} />
      </DeferredOwnerDisclosure>
      <DeferredOwnerDisclosure label="Открыть команду и роли">
        <TeamSection baseApi={baseApi} headers={headers} getJson={getJson} postJson={postJson} />
      </DeferredOwnerDisclosure>
      <DeferredOwnerDisclosure label="Открыть историю тарифов">
        <TariffHistorySection baseApi={baseApi} headers={headers} getJson={getJson} />
      </DeferredOwnerDisclosure>
      <DeferredOwnerDisclosure label="Открыть расходы и лимиты ИИ">
        <AiBudgetSection baseApi={baseApi} headers={headers} getJson={getJson} initialGetJson={initialGetJson} />
      </DeferredOwnerDisclosure>
      <DeferredOwnerDisclosure label="Открыть восстановление действий">
        <RecoverySection baseApi={baseApi} headers={headers} getJson={getJson} />
      </DeferredOwnerDisclosure>
      <DeferredOwnerDisclosure label="Открыть обучение на результатах экспериментов">
        <LearningReviewSection baseApi={baseApi} headers={headers} getJson={getJson} />
      </DeferredOwnerDisclosure>
    </section>
  </OwnerControlScope.Provider>;
}
