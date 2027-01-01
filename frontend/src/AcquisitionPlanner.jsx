import { useEffect, useMemo, useRef, useState } from "react";
import { DeferredWorkspacePanel, useDeferredWorkspaceGeneration } from "./DeferredWorkspacePanel.jsx";
import {
  ACQUISITION_ADVANCED_FIELDS,
  ACQUISITION_DEFAULTS,
  ACQUISITION_FIELDS,
  ACQUISITION_PRIMARY_FIELDS,
  acquisitionPayload,
  formatMetric as fmt,
  isAcquisitionFormValid
} from "./acquisitionPlannerModel.js";
import { exactMarketSelection, marketAttempt, marketAttemptReadback, marketObservationIdentity } from "./marketObservationIntent.mjs";
import "./AcquisitionPlanner.css";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
function renderFields(fields, form, update, disabled, valid) {
  return fields.map(([key, label, hint, min, max, step]) => (
    <label key={key}>
      {label}
      <input type="number" min={min} max={max} step={step} value={form[key]} onChange={update(key)} disabled={disabled} aria-invalid={!valid} />
      <small>{hint}</small>
    </label>
  ));
}

const PROMOTION_LAUNCH_ENABLED = String(import.meta.env.VITE_BAI_PROMOTION_LAUNCH || "").toLowerCase() === "true";
const LAUNCH_CHECKS = {
  plan_feasible: "Цель достижима", economics_sustainable: "Экономика устойчива",
  budget_cap_positive: "Недельный лимит положительный", provider_known: "Рекламный кабинет известен",
  provider_write_capability: "Можно создавать кампании", provider_verification_capability: "Можно проверить результат",
  provider_production_ready: "Боевой доступ проверен"
};

// P3-47: real launch — ad draft -> owner approves the exact weekly cap -> executor publishes (default OFF).
// Every step is a business_admin@v1 op through /actions/execute; the server refuses unless the ad cabinet is verified.
const PROMOTION_APPLY_ENABLED = import.meta.env.VITE_BAI_PROMOTION_APPLY === "true";
// P4-1: Yandex Direct cabinet of the CURRENT business — OAuth, campaign/ad group read back by the executor,
// verified image; publication only via the executor (business_admin@v1) and the canonical ads gateway.
const DIRECT_CONNECTION_ENABLED = import.meta.env.VITE_BAI_DIRECT_CONNECTION === "true";
const APPLY_STEPS = { select_target: "Кампания и группа (проверено кабинетом)", verified_creative: "Изображение (загружено и проверено)",
  ad_draft: "Черновик объявления", request_exact_cap_approval: "Запрос согласия на точный лимит",
  owner_approves_exact_cap: "Ваше подтверждение лимита", executor_publish: "Публикация исполнителем" };

function readFileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || "").split(",")[1] || "");
    reader.onerror = () => reject(new Error("file"));
    reader.readAsDataURL(file);
  });
}

function oauthReturn() {
  try {
    const q = new URLSearchParams(window.location.search);
    return q.get("code") && q.get("state") ? { code: q.get("code"), state: q.get("state") } : null;
  } catch {
    return null;
  }
}

export function DirectCabinet({ direct, onExecute, onSelect }) {
  const [view, setView] = useState(null);
  const [note, setNote] = useState("");
  const [login, setLogin] = useState("");
  const [target, setTarget] = useState({ account_id: "", campaign_id: "", ad_group_id: "" });
  const [creative, setCreative] = useState(null);
  const [pending, setPending] = useState(oauthReturn);
  const [connecting, setConnecting] = useState(false);
  const [funding, setFunding] = useState({account_id:"",scope:"",amount_minor:""});
  const [fundingAttempt, setFundingAttempt] = useState(null);
  const [fundingBusy, setFundingBusy] = useState(false);
  const [reserveTarget,setReserveTarget] = useState("");
  const [fundingClock,setFundingClock] = useState(()=>Date.now());
  useEffect(()=>{const timer=setInterval(()=>setFundingClock(Date.now()),1000);return ()=>clearInterval(timer);},[]);
  useEffect(() => {
    if (pending) {
      // Keep OAuth credentials only in this page's memory, not browser history after callback.
      const url = new URL(window.location.href);
      url.searchParams.delete("code"); url.searchParams.delete("state");
      window.history.replaceState(window.history.state, "", url.toString());
    }
  }, [pending]);
  const [unavailable, setUnavailable] = useState(true);
  const directLoadSequence=useRef(0);
  const reload = async () => {
    const sequence=++directLoadSequence.current;
    setUnavailable(true); setView(null);
    try { const fresh=await direct.load();if(sequence!==directLoadSequence.current)return;setView(fresh);setUnavailable(false); } catch (reason) {
      if(sequence!==directLoadSequence.current)return;
      const next={account_id:"",campaign_id:"",ad_group_id:""};setTarget(next);onSelect?.({target:next,creative});
      // Stand finding: say WHY (no executor transport registered for this business) instead of a bare "недоступен"
      // followed by a «Подключить кабинет» button that can only fail with an OAuth hint.
      setUnavailable(true);
      setNote(reason?.message === "direct_connection_disabled"
        ? "Подключение Директа на сервере не настроено: для этого бизнеса не зарегистрирован транспорт исполнителя. Подключить кабинет и публиковать сейчас нельзя."
        : `Кабинет Директа недоступен${reason?.httpStatus ? ` (ошибка ${reason.httpStatus})` : ""}.`);
    }
  };
  useEffect(() => { if (DIRECT_CONNECTION_ENABLED && direct) reload(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const inventoryFresh=!!view?.currency_observed_at && fundingClock>=Date.parse(view.currency_observed_at) && fundingClock-Date.parse(view.currency_observed_at)<=300000;
  useEffect(()=>{
    if(!view || !target.campaign_id)return;
    const campaign=inventoryFresh && (view.campaigns||[]).some(row=>row.account_id===target.account_id && row.campaign_id===target.campaign_id);
    const group=(view.ad_groups?.[`${target.account_id}|${target.campaign_id}`]||[]).some(row=>row.ad_group_id===target.ad_group_id);
    if(!campaign || target.ad_group_id && !group){
      const next=campaign?{...target,ad_group_id:""}:{account_id:"",campaign_id:"",ad_group_id:""};
      setTarget(next);onSelect?.({target:next,creative});
    }
  },[view,target,creative,onSelect,inventoryFresh]);
  if (!DIRECT_CONNECTION_ENABLED || !direct) return null;
  const run = async (op, arg, requestKey) => {
    if (unavailable || !view?.action) return;
    const key = requestKey || `direct-${view.action.business_id}-${crypto.randomUUID()}`;
    try {
      const outcome = await onExecute({ action_type: view.action.action_type, payload: { tenant_id: view.action.tenant_id, user_id: view.action.actor_id,
        business_id: view.action.business_id, channel: "web", op, arg } }, key);
      setNote(outcome?.status === "accepted" ? "Запрос принят. Результат появится после выполнения; обновите данные кабинета." : String(outcome?.text || outcome?.reason || outcome?.status || ""));
    } catch { setNote("Ответ не подтверждён. Данные кабинета перечитываются; повтор автоматически не выполняется."); }
    finally { await reload(); }
  };
  const connect = async () => {
    if (unavailable || pending) return;
    try { const out = await direct.connect(); if (out?.authorize_url) window.location.assign(out.authorize_url); } catch { setNote("Подключение не начато: проверьте настройки OAuth."); }
  };
  const complete = async () => {
    if (unavailable || connecting || !pending) return;
    setConnecting(true);
    try { await direct.complete({ ...pending, account_id: login.trim() }); setNote("Кабинет подключён к этому бизнесу."); await reload(); }
    catch { setNote("Подключение не подтверждено. Начните новую авторизацию — предыдущий код больше не принимается."); }
    finally { setPending(null); setConnecting(false); }
  };
  const upload = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      const staged = await direct.stage({ content_type: file.type, image_b64: await readFileBase64(file) });
      setCreative(staged);
      onSelect?.({ target, creative: staged });
    } catch { setNote("Изображение не принято (PNG/JPEG/GIF до 10 МБ)."); }
  };
  const pick = (next) => { setTarget(next); onSelect?.({ target: next, creative }); };
  const groups = inventoryFresh ? view?.ad_groups?.[`${target.account_id}|${target.campaign_id}`] || [] : [];
  const connected = (view?.connections || []).filter((row) => row.connected);
  const fresh = p=>p && fundingClock-Date.parse(p.observed_at)<300000 && fundingClock>=Date.parse(p.observed_at);
  const candidateProof = view?.funding_accounts?.[funding.account_id];
  const proof = fresh(candidateProof) ? candidateProof : null;
  const validFunding = proof && funding.scope && /^\d+$/.test(funding.amount_minor) && Number.isSafeInteger(Number(funding.amount_minor)) && Number(funding.amount_minor)>0 && Number(funding.amount_minor)<=1e12;
  const assessment = view?.funding_assessments?.[funding.account_id];
  const assess = async () => {
    if (!proof || fundingBusy || reserveTarget && (!/^\d+$/.test(reserveTarget) || !Number.isSafeInteger(Number(reserveTarget)) || Number(reserveTarget)<=0 || Number(reserveTarget)>1e12)) return;
    if(!window.confirm("Прочитать остаток и расходы кабинета за семь завершённых дней? Оплата не инициируется.")) return;
    setFundingBusy(true);try {await run("ad_funding_assess",JSON.stringify({account_id:funding.account_id,currency:proof.currency,target_minor:reserveTarget?Number(reserveTarget):null}));}
    catch {setNote("Проверка остатка и расходов не завершена. Повторите чтение.");}finally {setFundingBusy(false);}
  };
  const submitFunding = async () => {
    if (!validFunding || fundingBusy) return;
    if (!window.confirm("Сохранить только локальное намерение пополнения? Счёт не выставляется, оплата не инициируется, деньги остаются у вас.")) return;
    const fields = {account_id:funding.account_id,scope:funding.scope,amount_minor:Number(funding.amount_minor),currency:proof.currency};
    const json = JSON.stringify(fields);
    const attempt = fundingAttempt?.fields===json ? fundingAttempt : {fields:json,key:crypto.randomUUID()};
    setFundingAttempt(attempt);setFundingBusy(true);
    try { await run("ad_funding_handoff",JSON.stringify({...fields,request_key:attempt.key}),"direct-funding-"+attempt.key); }
    catch { setNote("Ответ о локальном запросе не получен. Повторите с теми же данными или обновите кабинет."); }
    finally { setFundingBusy(false); }
  };
  return (
    <div className="planner-direct" aria-label="Кабинет Яндекс Директа">
      <h4>Кабинет Яндекс Директа этого бизнеса</h4>
      {note ? <p role="status">{note}</p> : null}
      {pending ? <div><label>Логин кабинета<input value={login} onChange={(e) => setLogin(e.target.value)} /></label>
        <button type="button" className="primary" disabled={unavailable || !login.trim() || connecting} onClick={complete}>Завершить подключение</button></div> : null}
      {connected.length ? <p>Подключено: {connected.map((row) => row.account_id).join(", ")}. Публикация — только после проверки прав этого подключения.</p>
        : null}
      {!unavailable && !pending ? <button type="button" className="ghost" onClick={connect}>Подключить кабинет</button> : null}
      {connected.length ? <div>
        <section aria-label="Валюта и пополнение рекламного кабинета">
          <h5>Валюта кабинета, бюджет и пополнение</h5>
          {connected.map((row) => <p key={row.account_id}>{row.account_id}: {view?.account_currencies?.[row.account_id]
            ? `валюта последней проверки — ${view.account_currencies[row.account_id]}`
            : "валюта не подтверждена. Загрузите кампании из кабинета."}</p>)}
          {view?.currency_observed_at ? <small>Проверено: {view.currency_observed_at}</small> : null}
          {view?.account_balances && connected.map(row=><p key={"balance-"+row.account_id}>{row.account_id}: {view.account_balances[row.account_id]?.state === "historical_observation" ? `последнее наблюдение ${view.account_balances[row.account_id].balance_minor} мин. ед. ${view.account_balances[row.account_id].currency}, ${view.account_balances[row.account_id].observed_at}` : "Баланс не подтверждён."} <button type="button" className="ghost" onClick={()=>run("ad_balance",row.account_id)}>Обновить баланс</button></p>)}
          <p>BusinessAIOS не принимает деньги и не выставляет счёт. Способы и валюты платежа определяет площадка. Внутренний бюджет не является балансом рекламного кабинета.</p>
          {view?.funding_scopes ? <section aria-label="Локальный запрос пополнения">
            <h5>Подготовить пополнение в официальном кабинете</h5>
            <label>Рекламный кабинет<select value={funding.account_id} onChange={e=>{setReserveTarget("");setFunding({...funding,account_id:e.target.value});}}><option value="">Выберите кабинет</option>{connected.map(r=><option key={r.account_id} value={r.account_id}>{r.account_id}</option>)}</select></label>
            <button type="button" disabled={!funding.account_id || fundingBusy} onClick={()=>run("ad_funding_check",funding.account_id)}>Проверить аккаунт и валюту</button>
            <p>{proof ? `Подтверждена валюта кабинета: ${proof.currency}. Это не подтверждённая валюта платежа.` : "Сначала проверьте аккаунт и валюту. Платёжные возможности не подтверждены."}</p>
            <section aria-label="Остаток и расходы выбранного кабинета">
              <label>Желаемый остаток в минимальных единицах (необязательно)<input value={reserveTarget} inputMode="numeric" onChange={e=>setReserveTarget(e.target.value)}/></label>
              <button type="button" disabled={!proof || fundingBusy || reserveTarget && (!/^\d+$/.test(reserveTarget) || !Number.isSafeInteger(Number(reserveTarget)) || Number(reserveTarget)<=0 || Number(reserveTarget)>1e12)} onClick={assess}>Проверить остаток и расходы</button>
              {assessment && fresh(assessment) ? <><p>Общий счёт: {assessment.balance_minor} мин. ед. {assessment.currency}, наблюдение {assessment.observed_at}.</p>
                <p>Наблюдаемые расходы всего кабинета за {assessment.period_start} — {assessment.period_end}: {assessment.spend_micros} микроед. {assessment.currency} (с НДС).</p>
                <p>{({below_owner_target:"Остаток ниже вашей цели.",target_covered:"Заданный остаток покрыт на момент наблюдения.",nonpositive_observed:"Наблюдаемый остаток неположительный; возможности овердрафта неизвестны.",target_unspecified:"Порог остатка не задан."})[assessment.readiness]} {assessment.target_minor!==null?`Заданный вами остаток: ${assessment.target_minor} мин. ед. ${assessment.currency}.`:"Целевой остаток не указан."} {assessment.recommended_minor!==null?`Разница до цели: ${assessment.recommended_minor} мин. ед. ${assessment.currency}.`:"Сумма пополнения не рекомендована."}</p>
                <p>Это расчёт разницы до вашей цели, не прогноз расхода, счёт или подтверждённая сумма платежа. Срок исчерпания средств неизвестен.</p></> : <p>Текущая проверка баланса и расходов отсутствует, остаток до цели и срок исчерпания неизвестны.</p>}
            </section>
            <label>Назначение запроса<select value={funding.scope} onChange={e=>setFunding({...funding,scope:e.target.value})}><option value="">Выберите бизнес, направление или продукт</option>{view.funding_scopes.map(([k,title])=><option value={k} key={k}>{title}</option>)}</select></label>
            <label>Желаемая сумма в минимальных денежных единицах<input inputMode="numeric" value={funding.amount_minor} onChange={e=>setFunding({...funding,amount_minor:e.target.value})}/></label>
            <button type="button" className="primary" disabled={!validFunding || fundingBusy} onClick={submitFunding}>Подготовить запрос пополнения</button>
            <button type="button" className="ghost" disabled={fundingBusy} onClick={()=>{setFundingAttempt(null);setReserveTarget("");setFunding({account_id:"",scope:"",amount_minor:""});}}>Новый запрос</button>
            <p>Назначение не создаёт отдельного счёта продукта. Пополнение подтверждается только площадкой.</p>
            {(view.funding_history||[]).map(r=><div key={r.receipt_id}><p>{r.account_id} · {r.amount_minor} мин. ед. {r.currency} · {r.selection} · {r.status} · до {r.expires_at}</p>
              {r.manual_cabinet_url==="https://direct.yandex.ru/" && fundingClock<Date.parse(r.expires_at) && fresh(view.funding_accounts?.[r.account_id]) ? <><a href={r.manual_cabinet_url} target="_blank" rel="noopener noreferrer">Открыть официальный кабинет Директа</a><p>Войдите именно в указанный логин. Сумма не передана, счёт не выставлен, зачисление не проверено. Платёж выполните непосредственно у провайдера.</p></> : <p>Переход по этому запросу недоступен: проверьте право, аккаунт, назначение или срок.</p>}</div>)}
          </section> : null}

        </section>
        <button type="button" className="ghost" onClick={reload}>Обновить данные кабинета</button>
        <button type="button" className="ghost" onClick={() => run("ad_targets", "")}>Загрузить кампании из кабинета</button>
        <select aria-label="Кампания рекламного кабинета" value={`${target.account_id}|${target.campaign_id}`} onChange={(e) => { const [account_id, campaign_id] = e.target.value.split("|"); pick({ account_id, campaign_id, ad_group_id: "" }); }}>
          <option value="|">Кампания…</option>
          {(inventoryFresh ? view?.campaigns || [] : []).map((row) => <option key={`${row.account_id}|${row.campaign_id}`} value={`${row.account_id}|${row.campaign_id}`}>{row.name} ({row.state}/{row.status})</option>)}
        </select>
        {target.campaign_id ? <button type="button" className="ghost" onClick={() => run("ad_targets", `${target.account_id} | ${target.campaign_id}`)}>Загрузить группы</button> : null}
        <select aria-label="Группа рекламной кампании" value={target.ad_group_id} onChange={(e) => pick({ ...target, ad_group_id: e.target.value })}>
          <option value="">Группа…</option>
          {groups.map((row) => <option key={row.ad_group_id} value={row.ad_group_id}>{row.name} ({row.status})</option>)}
        </select>
        <label>Изображение объявления<input type="file" accept="image/png,image/jpeg,image/gif" onChange={upload} /></label>
        {creative ? <span>Изображение подготовлено ({Math.round(creative.size_bytes / 1024)} КБ); загрузка в кабинет — шагом исполнителя.</span> : null}
      </div> : null}
      {(view?.drafts || []).filter((row) => row.publication).map((row) => <p key={row.draft_id}>«{row.title}»: {row.publication.status === "verified"
        ? `принято и включено в кабинете (ID ${row.publication.provider_object_id}), показы не проверены` : `статус ${row.publication.status}`}
        {row.publication.status === "pending" ? <button type="button" className="ghost small" onClick={() => run("ad_status", row.draft_id)}>Проверить в кабинете</button> : null}</p>)}
    </div>
  );
}

function MarketObservations({ enabled, load, tenantId, businessId, onExecute }) {
  const [snapshot, setSnapshot] = useState(null);
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(null);
  const active = useRef(true);
  const busyRef = useRef(false);
  const savingRef = useRef(false);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const refresh = async () => {
    if (!enabled || !load || busyRef.current || !active.current) return;
    busyRef.current = true;
    setBusy(true); setSnapshot(null); setError("");
    try {
      const result = await load();
      if (!active.current) return;
      if (result.tenant_id !== tenantId || result.business_id !== businessId || result.buyer_demand_verified !== false ||
          result.write_actions_enabled !== false || !Array.isArray(result.observations) || !Array.isArray(result.opportunities) ||
          new Set(result.opportunities.map(row => row.action_hints?.market_opportunity_id)).size !== result.opportunities.length ||
          result.opportunities.some(row => typeof row.action_hints?.market_opportunity_id !== "string" || !row.action_hints.market_opportunity_id || typeof row.action_hints.market_review_revision !== "string") ||
          result.observations.some(row => typeof row.evidence_id !== "string" || typeof row.query !== "string" ||
            !row.summary?.observed_at || (row.summary.evidence_kind === "public_procurement_notice" ? (
            !Number.isSafeInteger(row.summary.matching_public_notices) || row.summary.matching_public_notices < 0 || !Array.isArray(row.notices) || row.notices.length > 10 || row.notices.some(notice => !/^[0-9]{1,8}-[0-9]{4}$/.test(notice.external_id) || notice.title !== "TED №" + notice.external_id || notice.url !== "https://ted.europa.eu/en/notice/" + notice.external_id + "/html" || notice.evidence?.not_customer_count !== true || typeof notice.evidence.publication_date !== "string")) : (
            row.summary.evidence_kind !== "public_repository_activity" ||
            !Number.isSafeInteger(row.summary.matching_public_repositories) || row.summary.matching_public_repositories < 0 ||
            !Array.isArray(row.repositories) || row.repositories.some(repo => typeof repo.title !== "string" ||
              !/^[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+$/.test(repo.title) || repo.url !== "https://github.com/" + repo.title ||
              repo.evidence?.not_customer_count !== true || ["stars", "forks", "open_issues"].some(k => !Number.isSafeInteger(repo.evidence[k]) || repo.evidence[k] < 0)))))) {
        throw new Error("Сервер не подтвердил происхождение данных.");
      }
      setSnapshot(result);
      setSelected(previous => exactMarketSelection(previous, result.opportunities));
      return result;
    } catch (reason) {
      if (active.current) {
        setSelected("");
        setError("Не удалось прочитать подтверждённые наблюдения: " + (reason.message || "ошибка сети"));
      }
    } finally { busyRef.current = false; if (active.current) setBusy(false); }
  };
  const opportunity = snapshot?.opportunities?.find(row => marketObservationIdentity(row) === selected);
  const hints = opportunity?.action_hints;
  const safe = Boolean(selected) && enabled && exactMarketSelection(selected, snapshot?.opportunities) === selected &&
    snapshot?.observations?.some(row => row.evidence_id === hints?.market_evidence_id && (row.summary.evidence_kind === "public_procurement_notice" ? row.notices : row.repositories)?.some(item => item.url === hints.market_source_url));
  const selectOpportunity = next => {
    if (busyRef.current || savingRef.current) return;
    setSelected(next);
    if (next && pending && next !== pending.identity) {
      setPending(null);
      setError("Выбраны новые данные. Новая гипотеза будет сохранена только по вашему явному запросу.");
    } else if (!pending) setError("");
  };
  const save = async () => {
    if (!safe || savingRef.current || busyRef.current || !onExecute || opportunity.saved_hypothesis_ids.length) return;
    savingRef.current = true;
    setSaving(true); setError("");
    let failure = "";
    let attempt = pending;
    try {
      if (!attempt || attempt.identity !== selected) {
        const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(hints.review_key));
        if (!active.current) return;
        const key = "market-funnel-" + Array.from(new Uint8Array(digest), v=>v.toString(16).padStart(2,"0")).join("");
        attempt = marketAttempt({tenantId, businessId, row:opportunity, key});
      }
      if (!active.current || attempt.identity !== selected) return;
      setPending(attempt);
      try {
        const outcome = await onExecute(attempt.request, attempt.key);
        if (String(outcome?.status || "").toLowerCase() !== "verified") failure = outcome?.reason || "операция не подтверждена";
      } catch (reason) {
        failure = reason.message || "ошибка";
      }
      if (!active.current) return;
      const fresh = await refresh();
      if (!active.current) return;
      const readback = marketAttemptReadback(attempt, fresh);
      if (readback === "confirmed") {
        setPending(null);
      } else if (readback === "same-unconfirmed") {
        setError("Сохранение не подтверждено. Повтор использует тот же запрос и ключ. " + failure);
      } else {
        setSelected("");
        setError("Сохранение не подтверждено: данные изменились или недоступны. Выберите актуальные данные явно. " + failure);
      }
    } catch (reason) {
      if (active.current) setError("Сохранение не подтверждено: " + (reason.message || "ошибка"));
    } finally { savingRef.current = false; if (active.current) setSaving(false); }
  };
  return <section aria-label="Наблюдения открытого рынка" className="panel planner-panel">
    <h3>Наблюдения открытых продуктов</h3>
    <p>Открытые репозитории и опубликованные извещения TED помогают выбирать темы для исследования, но не подтверждают спрос, продажи или число покупателей. Реклама не запускается.</p>
    <button className="ghost" type="button" disabled={!enabled || !load || busy || saving} onClick={refresh}>{busy ? "Читаем…" : "Показать наблюдения"}</button>
    {error ? <p role="alert">{error}</p> : null}
    {snapshot ? <>
      {snapshot.opportunities.length ? <label>Выберите приоритетную тему исследования
        <select value={selected} disabled={saving || busy} onChange={event => selectOpportunity(event.target.value)}>
          <option value="">Не выбрано</option>
          {snapshot.opportunities.map(row => <option key={row.action_hints?.market_opportunity_id} value={marketObservationIdentity(row)}>{row.action_hints?.market_source_url} — {row.action_hints?.research_focus}</option>)}
        </select></label> : null}
      {safe ? <article aria-label="Гипотеза коммерческой воронки">
        <h4>{opportunity.title}</h4><p>Выбранный источник: {hints.market_source_url}</p>
        <p>{opportunity.mechanism}</p><p>{opportunity.expected_impact}</p>
        <p>Проверять на следующих не менее {hints.minimum_sample} лидах за период сравнения. Бизнес целиком; не подтверждённый спрос конкретного продукта. Бюджет: 0. Реклама не изменяется.</p>
        {opportunity.saved_hypothesis_ids.length ? <p role="status">Гипотеза сохранена и обнаружена в каноническом backlog.</p> :
          <button type="button" className="ghost" disabled={saving || busy || !onExecute} onClick={save}>Сохранить гипотезу через DecisionCore</button>}
      </article> : <p>Выберите подтверждённую приоритетную тему исследования. Без неё, актуального наблюдения и однозначных потерь CRM гипотеза не сохраняется.</p>}
      {snapshot.history_limited ? <p>Отображается ограниченная часть истории: последние 30 наблюдений и отдельные проверенные источники не более 30 приоритетных тем.</p> : null}
      {!snapshot.observations.length ? <p>Для этого бизнеса ещё нет подтверждённых наблюдений.</p> : null}
      {snapshot.observations.map(row => <article key={row.evidence_id}>
        <h4>{row.query}</h4>
        <p>Дата наблюдения: {row.summary.observed_at}</p>
        {row.summary.evidence_kind === "public_procurement_notice" ? <>
        <p>TED · опубликованных извещений: {row.summary.matching_public_notices}; в выборке {row.notices.length}{row.summary.sample_limited ? " (ограниченная выборка)" : ""}.</p>
        <ul>{row.notices.map(notice => <li key={notice.external_id}><a href={notice.url} target="_blank" rel="noopener noreferrer">{notice.title}</a> · опубликовано {notice.evidence.publication_date}</li>)}</ul>
        <p>Активные извещения могут быть давними. Не доказательство спроса, продаж или права на участие; только исследование.</p>
        </> : <>
        <p>Совпадений открытых репозиториев: {row.summary.matching_public_repositories}; в выборке {row.repositories.length}{row.summary.sample_limited ? " (ограниченная выборка)" : ""}.</p>
        <details><summary>Посмотреть источники</summary><ul>{row.repositories.map(repo => <li key={repo.external_id}>
          <a href={repo.url} target="_blank" rel="noopener noreferrer">{repo.title}</a>: звёзды {repo.evidence.stars}, форки {repo.evidence.forks}, открытые вопросы {repo.evidence.open_issues}
        </li>)}</ul></details>
        <p>Следующий шаг исследования: проверить, кто решает аналогичную задачу и есть ли независимые подтверждения потребности клиентов.</p></>}
        <small>Доказательство: {row.evidence_id.slice(-12)}</small>
      </article>)}
    </> : null}
  </section>;
}


const BUDGET_PERIODS = { daily: "День", weekly: "Неделя", monthly: "Месяц", total: "Общий лимит" };

export function AdvertisingBudget({load, onExecute, refreshEpoch=0, fundingPending=0}) {
  const [snapshot, setSnapshot] = useState(null);
  const [selection, setSelection] = useState("BUSINESS:");
  const [currency, setCurrency] = useState("RUB");
  const [limits, setLimits] = useState({daily: "", weekly: "", monthly: "", total: ""});
  const [stop, setStop] = useState(false);
  const [report, setReport] = useState({account_id:"", campaign_id:"", report_date:""});
  const [reservationId, setReservationId] = useState("");
  const [reserveAmount, setReserveAmount] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(true);
  const [loadedEpoch, setLoadedEpoch] = useState(-1);
  const loadSequence = useRef(0);
  const epochRef=useRef(refreshEpoch);epochRef.current=refreshEpoch;
  const initialized = useRef(false);
  const ready = !busy && !refreshing && !fundingPending && loadedEpoch===refreshEpoch;
  const select = (value, source = snapshot) => {
    setSelection(value);
    const old = source?.policies?.[value];
    const base = source?.policies?.["BUSINESS:"];
    setCurrency(old?.currency || base?.currency || "RUB");
    setLimits(Object.fromEntries(Object.keys(BUDGET_PERIODS).map(key => [key, String(old?.limits?.[key] ?? "")])));
    setStop(!!old?.emergency_stop);
  };
  const reload = async () => {
    const sequence=++loadSequence.current, epoch=epochRef.current;
    setRefreshing(true);
    try {
      const fresh=await load();
      if(sequence!==loadSequence.current || epoch!==epochRef.current) return;
      setSnapshot(fresh);setLoadedEpoch(epoch);
      // A funding receipt changes the shared CAS revision, not the owner's draft.
      // Keep user inputs on every re-read; the save confirmation shows current old and proposed values.
      if(!initialized.current){select(selection,fresh);initialized.current=true;}
    } catch { if(sequence===loadSequence.current){setSnapshot(null);setLoadedEpoch(-1);} }
    finally {if(sequence===loadSequence.current)setRefreshing(false);}
  };
  useEffect(() => { reload(); }, [refreshEpoch]); // eslint-disable-line react-hooks/exhaustive-deps
  const submit = async (op, params) => {
    if (!snapshot?.action || !ready) return;
    setBusy(true);
    try {
      const body = {action_type: "business_admin@v1", payload: {tenant_id: snapshot.action.tenant_id,
        business_id: snapshot.action.business_id, user_id: snapshot.action.actor_id, channel: "web",
        op, arg: JSON.stringify({...params, revision: snapshot.revision})}};
      const answer = await onExecute(body, "budget-" + crypto.randomUUID());
      setNotice(answer?.text || answer?.reason || "Запрос передан исполнителю. Проверьте обновлённую ревизию.");
    } catch { setNotice("Изменение не подтверждено; данные перечитываются перед повтором."); }
    finally { await reload();setBusy(false); }
  };
  const valid = Object.values(limits).some(Boolean) && Object.values(limits).every(value =>
    value === "" || (/^\d+$/.test(value) && Number.isSafeInteger(Number(value)) && Number(value) <= 1e12));
  if (!snapshot) return <div><p>Локальные рекламные лимиты пока недоступны: требуется подтверждённый бизнес и право управления платежами.</p><button type="button" className="ghost" disabled={refreshing} onClick={reload}>Обновить лимиты</button></div>;
  const old = snapshot.policies[selection];
  const save = () => {
    const next = Object.fromEntries(Object.entries(limits).map(([k, v]) => [k, v === "" ? null : Number(v)]));
    if (ready && snapshot.budget_timezone && !snapshot.budget_timezone_mismatch && window.confirm(`Изменить ${selection} (${currency})? Старые лимиты: ${JSON.stringify(old?.limits || {})}. Новые: ${JSON.stringify(next)}. Резерв: ${old?.held_minor ?? 0}. Фактические расходы и доступный остаток неизвестны. Аварийный стоп: ${stop ? "да" : "нет"}. Деньги не списываются.`))
      submit("ad_budget_set", {scope: selection, currency, timezone: snapshot.budget_timezone, limits: next, emergency_stop: stop});
  };
  return <section aria-label="Локальные рекламные бюджеты">
    <h4>Локальные рекламные бюджеты · ревизия {snapshot.revision}</h4>
    {!ready && !busy ? <p role="status">Актуализируем рекламные лимиты. Ваши заполненные поля сохранены.</p> : null}
    <p>Лимиты и резервы не являются средствами на банковском счёте. Полнота фактических расходов и доступный остаток не подтверждены. Запуск и увеличение расходов заблокированы до проверки провайдера.</p>
    <h5>Наблюдаемые отчёты расходов Директа</h5>
    <p>Отдельные отчёты по кампаниям и дням, с НДС, московское время. Суммы для консервативного контроля лимитов включают исторические наблюдения без строгого доказательства источника; раздельная сверка доступна в отчёте продаж. Провайдер может корректировать статистику. Данные не распределены между направлениями и товарами и не составляют полный расход бизнеса.</p>
    {Object.entries(snapshot.observed_cost_micros || {}).map(([cur, periods])=><p key={cur}>{cur}: {Object.entries(BUDGET_PERIODS).map(([k, title])=>title+": "+(periods[k] == null ? "нет отчётов" : (BigInt(periods[k])/1000000n).toString()+" "+cur+" + "+(BigInt(periods[k])%1000000n).toString()+" микроед.")).join("; ")}</p>)}
    {snapshot.observed_cost_periods_comparable === false ? <p>Периоды отчётов Директа нельзя сопоставить с лимитами бизнеса.</p> : null}
    {snapshot.observed_cost_exceeds_business_limits?.length ? <p role="alert">Даже неполные отчёты превышают лимиты бизнеса: {snapshot.observed_cost_exceeds_business_limits.map(k=>BUDGET_PERIODS[k]).join(", ")}.</p> : null}
    <label>Логин подтверждённого рекламного кабинета<input value={report.account_id} onChange={e=>setReport({...report,account_id:e.target.value})}/></label>
    <label>ID рекламной кампании<input inputMode="numeric" value={report.campaign_id} onChange={e=>setReport({...report,campaign_id:e.target.value})}/></label>
    <label>Дата отчёта Директа<input type="date" value={report.report_date} onChange={e=>setReport({...report,report_date:e.target.value})}/></label>
    <button type="button" className="ghost" disabled={!ready || !report.account_id.trim() || !/^\d+$/.test(report.campaign_id) || !Number.isSafeInteger(Number(report.campaign_id)) || Number(report.campaign_id)<=0 || !report.report_date}
      onClick={()=>window.confirm("Получить только отчёт расходов из подключённого кабинета? Реклама не изменяется и не запускается.") && submit("ad_budget_sync",{scope:"BUSINESS:",...report,campaign_id:Number(report.campaign_id)})}>Сверить расходы за выбранный день</button>
    {Object.values(snapshot.provider_costs || {}).map(r=><p key={r.client_id+"-"+r.campaign_id+"-"+r.report_date}>{r.account_id} · Кампания {r.campaign_id} · {r.report_date} · {r.cost_micros} микроед. {r.currency} · Получено {r.observed_at} · {r.verification_contract === "direct_exact_clients_tsv_v1" ? "Строгое чтение источника" : "Историческое наблюдение, строгая проверка источника не доказана"}</p>)}
    {notice ? <p role="status">{notice}</p> : null}
    {Object.entries(snapshot.policies).map(([scope, p]) => <div key={scope}>
      <strong>{scope} · {p.currency} · {p.emergency_stop ? "СТОП" : "лимит задан"}</strong>
      <p>{Object.entries(p.limits).map(([k, v]) => `${BUDGET_PERIODS[k]}: ${v ?? "не задан"}`).join("; ")} (мин. единицы). Внутренний резерв: {p.held_minor}.</p>
      <button type="button" className="ghost" onClick={()=>select(scope)}>Изменить {scope}</button>
    </div>)}
    <label>Область бюджета (BUSINESS:, DIRECTION:ID или OFFERING:ID)<input value={selection} onChange={e=>select(e.target.value)} /></label>
    <label>Валюта ISO<input value={currency} onChange={e=>setCurrency(e.target.value.toUpperCase())} /></label>
    <label>Часовой пояс бизнеса IANA<input value={snapshot.budget_timezone || ""} readOnly /></label>
    {snapshot.budget_timezone_mismatch ? <p role="alert">Часовой пояс изменился. Новые лимиты и резервы заблокированы; прежние периоды не пересчитываются.</p> : null}
    {Object.entries(BUDGET_PERIODS).map(([key, title])=><label key={key}>{title} (в минимальных денежных единицах; пусто = не задано)
      <input inputMode="numeric" value={limits[key]} onChange={e=>setLimits({...limits,[key]:e.target.value})} /></label>)}
    <label><input type="checkbox" checked={stop} onChange={e=>setStop(e.target.checked)} />Аварийный стоп новых расходов</label>
    <button type="button" className="primary" disabled={!valid || !ready || !snapshot.budget_timezone || snapshot.budget_timezone_mismatch} onClick={save}>Подтвердить изменение локального лимита</button>
    <h5>Внутренний резерв (не списание)</h5>
    <label>Уникальный номер резерва<input value={reservationId} onChange={e=>setReservationId(e.target.value)} /></label>
    <label>Сумма резерва в минимальных денежных единицах<input inputMode="numeric" value={reserveAmount} onChange={e=>setReserveAmount(e.target.value)} /></label>
    <button type="button" className="ghost" disabled={!ready || !snapshot.budget_timezone || snapshot.budget_timezone_mismatch || !/^[A-Za-z0-9_.:-]{1,128}$/.test(reservationId) || !/^\d+$/.test(reserveAmount) || Number(reserveAmount)<=0 || !Number.isSafeInteger(Number(reserveAmount))}
      onClick={()=>window.confirm(`Создать только внутренний резерв ${reservationId}: ${reserveAmount} ${currency}? Деньги не списываются.`) && submit("ad_budget_hold",{scope:selection,reservation_id:reservationId,currency,amount_minor:Number(reserveAmount)})}>Подтвердить внутренний резерв</button>
    {Object.entries(snapshot.reservations).filter(([,r])=>r.status!=="released").map(([id,r])=><p key={id}>{id}: {r.amount_minor} {r.currency} · {r.status === "unknown" ? "неопределённый результат, требуется сверка" : "зарезервировано локально"}
      {r.status==="held" ? <button type="button" disabled={!ready} className="ghost" onClick={()=>window.confirm(`Освободить неподтверждённый провайдером локальный резерв ${id}?`) && submit("ad_budget_release",{scope:"BUSINESS:",reservation_id:id})}>Освободить резерв</button> : null}</p>)}
    <button type="button" className="ghost" disabled={refreshing || busy} onClick={reload}>Обновить лимиты</button>
  </section>;
}

export function AcquisitionPlanner({ enabled, onEvaluate, onLaunch, onExecute, direct, marketObservation, loadBudget, eventLandings }) {
  const budgetIdentity = useMemo(() => ({}), [eventLandings?.tenantId, eventLandings?.businessId, eventLandings?.sessionKey]);
  const budgetScope = useDeferredWorkspaceGeneration(budgetIdentity);
  const [directChoice, setDirectChoice] = useState(null);
  const [fundingPending,setFundingPending]=useState(0);
  const [budgetEpoch,setBudgetEpoch]=useState(0);
  const executeDirect=async(...args)=>{
    setFundingPending(count=>count+1);
    try{return await onExecute(...args);}
    finally{setBudgetEpoch(epoch=>epoch+1);setFundingPending(count=>count-1);}
  };
  const [launch, setLaunch] = useState(null);
  const [adForm, setAdForm] = useState({ title: "", text: "", url: "https://" });
  const [applyPlan, setApplyPlan] = useState(null);
  const [applyDone, setApplyDone] = useState({});
  const [lastPayload, setLastPayload] = useState(null);
  const [form, setForm] = useState(ACQUISITION_DEFAULTS);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [result, setResult] = useState(null);
  const [evaluationOwner, setEvaluationOwner] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [eventList, setEventList] = useState({ owner: null, status: "idle", choices: [] });
  const [selectedEvent, setSelectedEvent] = useState(null);
  const eventScope = useRef(budgetIdentity);
  eventScope.current = budgetIdentity;
  const eventStatus = eventList.owner === budgetIdentity ? eventList.status : "idle";
  const eventChoices = eventList.owner === budgetIdentity ? eventList.choices : [];
  const eventSelection = selectedEvent?.owner === budgetIdentity ? selectedEvent.selection : null;
  const eventBlocked = ["loading", "empty", "error"].includes(eventStatus);
  const eventSequence = useRef(0);
  const evaluationSequence = useRef(0);
  const resetPlan = () => { setResult(null); setEvaluationOwner(null); setLaunch(null); setLastPayload(null); setApplyPlan(null); setError(""); };
  const invalidateEventPlan = () => {
    evaluationSequence.current++;
    setSelectedEvent(null);
    resetPlan();
  };
  useEffect(() => {
    eventSequence.current++; evaluationSequence.current++;
    setEventList({ owner: budgetIdentity, status: "idle", choices: [] });
    setSelectedEvent(null); setBusy(false); resetPlan();
    return () => { eventSequence.current++; evaluationSequence.current++; };
  }, [budgetIdentity]); // eslint-disable-line react-hooks/exhaustive-deps
  const loadEventChoices = async () => {
    if (!enabled || busy || eventStatus === "loading" || !eventLandings) return;
    const owner = budgetIdentity;
    const seq = ++eventSequence.current;
    const current = () => seq === eventSequence.current && eventScope.current === owner;
    setEventList({ owner, status: "loading", choices: [] });
    invalidateEventPlan();
    try {
      const fresh = await eventLandings.load();
      if (!current()) return;
      if (fresh.tenant_id !== eventLandings.tenantId || fresh.business_id !== eventLandings.businessId ||
          !Array.isArray(fresh.items) || fresh.items.some(row => !row || !["draft", "published"].includes(row.status) ||
            typeof row.event_id !== "string" || !row.event_id.trim() || !Number.isInteger(row.revision) || row.revision < 1) ||
          new Set(fresh.items.map(row => row.event_id)).size !== fresh.items.length) throw new Error("event_scope");
      const choices = fresh.items.filter(row => row.status === "published");
      setEventList({ owner, status: choices.length ? "ready" : "empty", choices });
    } catch {
      if (current()) setEventList({ owner, status: "error", choices: [] });
    }
  };
  const continueWithoutEvent = () => {
    if (busy || !["empty", "error"].includes(eventStatus)) return;
    eventSequence.current++;
    setEventList({ owner: budgetIdentity, status: "idle", choices: [] });
    invalidateEventPlan();
  };
  const selectEvent = (id) => {
    if (busy || eventStatus !== "ready") return;
    const row = eventChoices.find(item => item.event_id === id);
    if (id !== "" && !row) return;
    evaluationSequence.current++;
    setSelectedEvent(row ? { owner: budgetIdentity, selection: { event_id:row.event_id, revision:row.revision } } : null);
    resetPlan();
  };
  const validationFields = showAdvanced ? ACQUISITION_FIELDS : ACQUISITION_PRIMARY_FIELDS;
  const valid = isAcquisitionFormValid(form, validationFields);
  const update = (key) => (event) => {
    setForm((previous) => ({ ...previous, [key]: event.target.value }));
    resetPlan();
  };

  const evaluate = async () => {
    if (eventBlocked) return;
    if (!valid) {
      setResult(null);
      setError("Проверьте значения: все поля должны быть заполнены и попадать в допустимый диапазон.");
      return;
    }
    const sequence = ++evaluationSequence.current;
    const owner = budgetIdentity;
    const current = () => sequence === evaluationSequence.current && eventScope.current === owner;
    setBusy(true);
    resetPlan();
    try {
      const effectiveForm = showAdvanced ? form : {
        ...ACQUISITION_DEFAULTS,
        target_customers: form.target_customers,
        total_budget: form.total_budget,
        target_days: form.target_days,
        daily_budget: Number(form.target_days) > 0 ? Number(form.total_budget) / Number(form.target_days) : 0
      };
      const payload = {...acquisitionPayload(effectiveForm), ...(eventSelection ? {event_selection:eventSelection} : {})};
      const response = await onEvaluate(payload);
      if (!current()) return;
      if (eventSelection && (response.tenant_id !== eventLandings.tenantId || response.business_id !== eventLandings.businessId ||
          response.event_destination?.event_id !== eventSelection.event_id || response.event_destination?.revision !== eventSelection.revision ||
          !Number.isInteger(response.event_destination?.published_revision) || typeof response.event_destination?.url !== "string" ||
          !response.event_destination.url.startsWith("/public-site/events/") || response.write_actions_enabled !== false)) throw new Error("event_scope");
      setEvaluationOwner(owner); setLastPayload(payload); setResult(response);
    } catch {
      if (current()) setError(eventSelection ? "Событие недоступно или изменилось. Обновите список событий и повторите расчёт." : "Не удалось посчитать сценарий. Проверьте соединение и повторите попытку.");
    } finally {
      if (current()) setBusy(false);
    }
  };

  const dryRunLaunch = async () => {
    if (!PROMOTION_LAUNCH_ENABLED || !onLaunch || !lastPayload || busy || eventSelection) return;
    setBusy(true); setError("");
    try {
      const preview = await onLaunch({ plan_input: lastPayload, mode: "dry_run", provider: "yandex_direct" });
      if (preview.mode !== "dry_run" || preview.spend_authorized !== false || !Array.isArray(preview.checks)) {
        throw new Error("unsafe");
      }
      setLaunch(preview);
    } catch {
      setError("Не удалось проверить запуск продвижения.");
    } finally {
      setBusy(false);
    }
  };

  const prepareApply = async () => {
    if (!PROMOTION_APPLY_ENABLED || !onLaunch || !lastPayload || busy || eventSelection || !launch?.apply_possible) return;
    setBusy(true);
    setError("");
    try {
      const directFields = DIRECT_CONNECTION_ENABLED && directChoice ? { target: directChoice.target, creative: directChoice.creative } : {};
      const plan = await onLaunch({ plan_input: lastPayload, mode: "apply", provider: launch.provider, ad: adForm, ...directFields });
      if (plan.mode !== "apply" || plan.execution_allowed !== false || plan.next_boundary !== "/actions/execute"
          || plan.action_type !== "business_admin@v1" || !Array.isArray(plan.operations)) throw new Error("unsafe");
      setApplyPlan(plan);
      setApplyDone({});
    } catch {
      setError("Запуск не подготовлен: сервер отказал (кабинет не проверен или данные объявления неверны).");
    } finally {
      setBusy(false);
    }
  };

  const runApplyStep = async (operation) => {
    if (!applyPlan || !onExecute || busy) return;
    setBusy(true);
    setError("");
    try {
      const key = "promotion-" + applyPlan.draft_id + "-" + operation.op;
      const outcome = await onExecute({ action_type: applyPlan.action_type, payload: { tenant_id: applyPlan.tenant_id,
        user_id: applyPlan.actor_id, business_id: applyPlan.business_id, channel: "web", op: operation.op, arg: operation.arg } }, key);
      const ok = String(outcome?.status || "").toLowerCase() === "ok" || outcome?.ok === true;
      if (!ok) throw new Error(outcome?.reason || outcome?.status || "отказ");
      setApplyDone((old) => ({ ...old, [operation.step]: true }));
    } catch (reason) {
      setError("Шаг не выполнен: " + (reason?.message || "ошибка сети") + ". Повтор использует тот же ключ.");
    } finally {
      setBusy(false);
    }
  };

  const visibleResult = evaluationOwner === budgetIdentity ? result : null;
  const plan = visibleResult?.plan || null;
  const economics = visibleResult?.economics || null;
  return (
    <section className="planner-shell" aria-labelledby="acquisition-planner-title">
      {marketObservation ? <MarketObservations key={marketObservation.sessionKey || "no-session"} enabled={enabled} {...marketObservation} onExecute={onExecute} /> : null}
      <article className="panel planner-panel">
        <div className="planner-heading">
          <div>
            <p className="eyebrow">Быстрый расчёт</p>
            <h2 id="acquisition-planner-title">Сколько клиентов можно получить с вашим бюджетом?</h2>
            <p className="muted-text">Укажите цель, бюджет и срок. Остальные параметры можно уточнить при желании.</p>
          </div>
          <span className="privacy-badge">Только расчёт</span>
        </div>
        {!enabled ? <div className="planner-session-note">Расчёт временно недоступен, пока защищённый вход в кабинет не восстановлен. Используйте «Повторить защищённый вход» в блоке подключений выше.</div> : null}
        {error ? <div className="planner-error" role="alert">{error}</div> : null}
        {enabled && loadBudget ? <DeferredWorkspacePanel key={budgetScope} label="Открыть локальные рекламные лимиты">
          <AdvertisingBudget load={loadBudget} onExecute={onExecute} refreshEpoch={budgetEpoch} fundingPending={fundingPending} />
        </DeferredWorkspacePanel> : null}
        {enabled ? <DirectCabinet direct={direct} onExecute={executeDirect} onSelect={setDirectChoice} /> : null}
        {eventLandings ? <section aria-label="Продвижение опубликованного события">
          <h3>Продвижение события — предварительный расчёт</h3>
          <button type="button" className="ghost" disabled={!enabled || busy || eventStatus === "loading"} onClick={loadEventChoices}>Обновить опубликованные события</button>
          {eventStatus === "loading" ? <p role="status">Загружаем опубликованные события…</p> : null}
          {eventStatus === "ready" ? <p role="status">Список опубликованных событий обновлён.</p> : null}
          {eventStatus === "empty" ? <p role="status">В полученном списке нет опубликованных событий.</p> : null}
          {eventStatus === "error" ? <p role="alert">Не удалось обновить опубликованные события. Повторите обновление списка.</p> : null}
          {["empty", "error"].includes(eventStatus) ? <button type="button" className="ghost" disabled={!enabled || busy} onClick={continueWithoutEvent}>Считать без привязки к событию</button> : null}
          <label>Опубликованное событие<select disabled={!enabled || busy || eventStatus !== "ready"} value={eventSelection?.event_id || ""} onChange={e=>selectEvent(e.target.value)}>
            <option value="">Не связывать с событием</option>
            {eventChoices.map(row=><option key={row.event_id} value={row.event_id}>{row.title || row.event_id}</option>)}
          </select></label>
          {eventSelection ? <p>Проверяется адрес опубликованной версии. Запуск и расход средств для этого сценария недоступны.</p> : null}
        </section> : null}
        <div className="planner-form planner-primary-form">{renderFields(ACQUISITION_PRIMARY_FIELDS, form, update, !enabled || busy, valid)}</div>
        <button type="button" className="ghost planner-advanced-toggle" onClick={() => setShowAdvanced((value) => !value)} disabled={!enabled || busy} aria-expanded={showAdvanced}>
          {showAdvanced ? "Скрыть дополнительные параметры" : "Уточнить расчёт вручную"}
        </button>
        {showAdvanced ? (
          <div className="planner-advanced-block">
            <p>Эти параметры необязательны для быстрого сценария. После подключения реальных данных {PUBLIC_BRAND} сможет опираться на фактические показатели бизнеса.</p>
            <div className="planner-form planner-advanced-form">{renderFields(ACQUISITION_ADVANCED_FIELDS, form, update, !enabled || busy, valid)}</div>
          </div>
        ) : null}
        <div className="planner-actions">
          <p>Это модель «что будет, если». После подключения реальных данных её можно сравнить с фактическими показателями бизнеса.</p>
          <button type="button" className="primary" onClick={evaluate} disabled={!enabled || busy || !valid || eventBlocked}>{busy ? "Считаем…" : "Рассчитать"}</button>
        </div>
        {plan ? <div className={`planner-result ${plan.feasible ? "feasible" : "constrained"}`}>
          <div className="planner-result-copy"><p className="eyebrow">{plan.feasible ? "Цель достижима" : "Есть ограничение"}</p><h3>{plan.headline}</h3><p>{plan.narrative}</p></div>
          <div className="planner-metrics"><div><small>Достижимо клиентов</small><strong>{fmt(plan.achievable_customers, 0)}</strong></div><div><small>Нужный бюджет</small><strong>{fmt(plan.required_budget)}</strong></div><div><small>Бюджет в день</small><strong>{fmt(plan.recommended_daily_budget)}</strong></div><div><small>Оценочный срок</small><strong>{plan.estimated_days === null ? "—" : `${fmt(plan.estimated_days, 1)} дн.`}</strong></div><div><small>Дефицит клиентов</small><strong>{fmt(plan.customer_gap, 0)}</strong></div><div><small>Дефицит бюджета</small><strong>{fmt(plan.budget_gap)}</strong></div></div>
          {economics ? <div className="planner-economics"><span>Стоимость клиента <strong>{fmt(economics.blended_cac)}</strong></span><span>Ценность / стоимость <strong>{fmt(economics.ltv_to_cac_ratio, 2)}</strong></span><span>Окупаемость <strong>{fmt(economics.payback_months, 1)} мес.</strong></span><span>Экономика <strong>{economics.sustainable ? "устойчивая" : "требует правки"}</strong></span></div> : null}
          {Array.isArray(plan.recommendations) && plan.recommendations.length ? <div className="planner-recommendations"><h4>Что изменить</h4>{plan.recommendations.slice(0, 3).map((item) => <div key={`${item.kind}-${item.priority}`}><strong>{item.title}</strong><p>{item.description}</p></div>)}</div> : null}
          {visibleResult?.event_destination ? <div role="status"><strong>Подтверждённое назначение события</strong><p>{visibleResult.event_destination.url}</p><p>Опубликованная ревизия: {visibleResult.event_destination.published_revision}. Только расчёт, без запуска рекламы.</p></div> : null}
          {PROMOTION_LAUNCH_ENABLED && !eventSelection ? <div className="planner-launch">
            <button type="button" className="primary" onClick={dryRunLaunch} disabled={!enabled || busy || !onLaunch}>Проверить запуск продвижения</button>
            {launch ? <div role="status">
              <p>Пробная проверка без расходов. Недельный предел: {fmt(launch.weekly_cap_minor / 100)} ₽.</p>
              <ul>{launch.checks.map((item) => <li key={item.check}>{item.passed ? "✓" : "✗"} {LAUNCH_CHECKS[item.check] || item.check}</li>)}</ul>
              <p>{launch.apply_possible ? "Проверки пройдены. Запуск возможен только после вашего подтверждения точного лимита в разделе согласований."
                : "Запуск пока невозможен: исправьте пункты, отмеченные ✗."}</p>
              {PROMOTION_APPLY_ENABLED && launch.apply_possible ? <div className="planner-apply">
                <label>Заголовок объявления<input maxLength={56} value={adForm.title} onChange={(e) => setAdForm((o) => ({ ...o, title: e.target.value }))} /></label>
                <label>Текст объявления<input maxLength={81} value={adForm.text} onChange={(e) => setAdForm((o) => ({ ...o, text: e.target.value }))} /></label>
                <label>Ссылка<input maxLength={500} value={adForm.url} onChange={(e) => setAdForm((o) => ({ ...o, url: e.target.value }))} /></label>
                <button type="button" className="primary" disabled={busy || !adForm.title.trim() || !adForm.text.trim()} onClick={prepareApply}>Подготовить запуск</button>
              </div> : null}
              {applyPlan ? <ol className="planner-apply-steps">
                {applyPlan.operations.map((operation, index) => {
                  const ready = applyPlan.operations.slice(0, index).every((prev) => applyDone[prev.step]);
                  return <li key={operation.step}>{APPLY_STEPS[operation.step] || operation.step}
                    {operation.step === "owner_approves_exact_cap" ? ` — «${applyPlan.approval_title}»` : ""}
                    {applyDone[operation.step] ? " ✓" : <button type="button" className="ghost" disabled={busy || !ready}
                      onClick={() => runApplyStep(operation)}>{operation.step === "owner_approves_exact_cap" ? `Подтверждаю лимит ${fmt(applyPlan.weekly_cap_minor / 100)} ₽/нед` : "Выполнить"}</button>}</li>;
                })}
              </ol> : null}
              {applyPlan ? <p>Объявление считается опубликованным только после подтверждения рекламным кабинетом.</p> : null}
            </div> : null}
          </div> : null}
          <p className="planner-disclaimer">Источник цифр в этом блоке — введённые вами предположения. Это не подтверждённые показатели бизнеса и не обещание результата.</p>
        </div> : null}
      </article>
    </section>
  );
}
