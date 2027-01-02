import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { validProgramEnrollment, validProgramEnrollmentList } from "./programEnrollmentReadback.js";
import { reconcilePresentation } from "./commercialReconciliation.js";
import { readGrowthCompletion } from "./matureGrowthReview.js";
import { CommercialEngagementReview } from "./CommercialEngagementReview.jsx";
import { classifyCostAttempt } from "./orderCostRecovery.js";
import { PartnerOpportunityWorkspace } from "./PartnerOpportunityWorkspace.jsx";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
const commercialPath = "/business-workspace/commercial";
const ORDER_PAYMENT_STORY = import.meta.env.VITE_BAI_ORDER_PAYMENT_STORY === "true";
// P3-49: invoices vs PSP-confirmed facts via the canonical billing reconciler (default OFF).
const COMMERCIAL_RECONCILIATION = import.meta.env.VITE_BAI_COMMERCIAL_RECONCILIATION === "true";
const DRIFT_LABELS = {
  commercial_paid_without_psp_proof: "Счёт отмечен оплаченным без подтверждения платёжной системы",
  commercial_psp_proof_without_full_payment: "Подтверждение платёжной системы есть, а счёт не оплачен полностью",
  commercial_paid_vs_psp_verified: "Итог: оплачено по счетам ≠ подтверждено платёжной системой",
  commercial_mixed_currency: "Разные валюты в сверке"
};
const STORY_STEPS = {
  inquiry: "Обращение", order_created: "Заказ", invoice_issued: "Счёт выставлен", checkout_opened: "Ссылка на оплату",
  payment_received: "Платёж поступил", paid_in_full: "Оплачено полностью", provider_verified: "Подтверждено платёжной системой"
};
const STORY_STATES = {
  draft: "Черновик", awaiting_checkout: "Ждёт ссылки на оплату", awaiting_payment: "Ждёт оплаты",
  partially_paid: "Оплачено частично", needs_reconciliation: "Оплачено, но не сверено",
  revenue_confirmed: "Поступление подтверждено и актуально", closed_without_revenue: "Закрыт без выручки",
  reversed: "Актуальная оплата недоступна для исполнения",
  legacy_provenance_unknown: "Историческая оплата, режим кабинета не установлен"
};
const headersFor = (key) => ({ "X-API-Key": key });
// An offer identifier can have several independent canonical currency quotes.
const OFFERING_PAGE_SIZE=50, MAX_OFFERING_PAGE=10000, EMPTY_OFFERINGS=[];
function readOfferingPage(response,tenantId,businessId,expectedPage) {
  if(response?.tenant_id!==tenantId||response.business_id!==businessId||response.offer_page!==expectedPage||response.slot_page!==0||
      !Number.isSafeInteger(response.offers_total)||response.offers_total<0||!/^[a-f0-9]{64}$/.test(response.view_revision||"")||
      !Array.isArray(response.offerings)||response.offerings.length!==Math.min(OFFERING_PAGE_SIZE,Math.max(0,response.offers_total-expectedPage*OFFERING_PAGE_SIZE))||
      response.offerings.some(o=>typeof o?.id!=="string"||!o.id||typeof o.title!=="string")||
      new Set(response.offerings.map(o=>o.id)).size!==response.offerings.length) return null;
  return {page:expectedPage,total:response.offers_total,revision:response.view_revision,items:response.offerings.map(o=>({...o,
    quote:o.quote?.offering_id===o.id&&o.quote.offer_id===o.id&&Number.isSafeInteger(o.quote.amount_minor)&&o.quote.amount_minor>0&&
      o.quote.currency==="RUB"&&/^[a-f0-9]{64}$/.test(o.quote.fingerprint)?o.quote:null}))};
}
const quoteChoiceKey=(offer,list)=>new Set(list.map(item=>item.offer_id)).size===list.length?offer.offer_id:JSON.stringify([offer.offer_id,offer.currency,offer.fingerprint]);
const receiptIsOrder = (order) => Boolean(
  order && typeof order.order_id === "string" && order.order_id &&
  typeof order.invoice_id === "string" && order.invoice_id &&
  Number.isSafeInteger(order.amount_minor) && order.amount_minor > 0 &&
  Number.isSafeInteger(order.paid_minor) && order.paid_minor >= 0 &&
  order.paid_minor <= order.amount_minor && typeof order.currency === "string" && order.currency
);
const isSafeCheckoutUrl = (url) => {
  if (typeof url !== "string" || url.length > 4096 || /[\x00-\x1f]/.test(url)) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" && Boolean(parsed.hostname) &&
      !parsed.username && !parsed.password && !parsed.hash;
  } catch {
    return false;
  }
};

const ORDER_REVIEW_TITLE = {
  commercial_yookassa_live_merchant_required: "Боевой кабинет не подтверждён",
  closed_order_or_invoice: "Заказ или счёт закрыт",
  payment_pending: "Ожидается подтверждение оплаты",
  payment_unverified: "Сумма учтена без подтверждения PSP",
  payment_authority_unconfigured: "Проверка актуальности оплаты недоступна",
  payment_reversed_or_disputed: "Актуальность оплаты не подтверждена (возврат, спор или проверка)",
  party_or_program_not_active: "Клиент, обращение или программа неактивны",
  invoice_recovery_required: "Исходный счёт не завершён", invoice_not_paid: "Счёт не подтверждён полностью", order_not_active: "Заказ неактивен",
  psp_not_verified: "Оплата не подтверждена PSP"
};
const STAGE_TITLE = { new: "новый", discovered: "новый", engaged: "контакт подтверждён", need_known: "потребность зафиксирована", checkout: "переход к оплате", contacted: "связались", qualified: "квалифицирован", offer_presented: "предложение отправлено",
  won: "сделка", lost: "отказ", do_not_contact: "не беспокоить" };
const MATURE_FUNNEL_STAGES = {impression_to_click:"Показы → переходы", click_to_bot_start:"Переходы → запуск бота", bot_start_to_lead:"Запуск бота → обращение", lead_to_qualification:"Обращение → квалификация", qualification_to_order:"Квалификация → заказ", order_to_payment:"Заказ → подтверждённая оплата", payment_to_repeat:"Оплата → повторная продажа"};
const MATURE_FUNNEL_REASONS = {exact_stage_binding_unavailable:"Нет точной связи событий", qualification_not_recorded:"Квалификация не зафиксирована", prior_qualified_order_not_recorded:"Нет заказа после подтверждённой квалификации", ambiguous_invoice_binding:"Неоднозначная связь со счётом", capture_proof_unavailable:"Не хватает доказательств оплаты", capture_not_recorded_in_window:"Подтверждённая оплата не зафиксирована в окне", repeat_capture_not_recorded_in_window:"Новая подтверждённая оплата по тому же обращению не зафиксирована после первой оплаты в окне"};
const MATURE_FUNNEL_DIAGNOSTICS = {creation_evidence_unavailable:"Обращения без пригодного доказательства создания (исключены)", order_without_prior_qualification:"Заказы без подтверждённой квалификации до создания", ambiguous_invoice_binding:"Заказы с неоднозначной связью счёта"};
const NEXT_ACTION_TITLE = {review: "Разобрать обращение", clarify_need: "Уточнить потребность", prepare_offer: "Подготовить предложение", review_order: "Проверить заказ", manual_contact: "Ручной контакт"};
const TERMINAL_LEAD = new Set(["won", "lost", "do_not_contact", "closed"]);
const leadLocalStart = (ms, timeZone) => {
  if (!Number.isSafeInteger(ms) || !ms || !timeZone) return "";
  try {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {timeZone, year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).formatToParts(ms).map(p=>[p.type,p.value]));
    return parts.year+"-"+parts.month+"-"+parts.day+"T"+parts.hour+":"+parts.minute;
  } catch { return ""; }
};
const qualificationCounts = (row) => [row.older_leads, row.older_captures, row.recent_leads, row.recent_captures, row.unverified_money_leads]
  .every(v => Number.isSafeInteger(v) && v >= 0) && row.older_captures <= row.older_leads && row.recent_captures <= row.recent_leads && row.unverified_money_leads <= row.older_leads + row.recent_leads;
const qualificationProposalsValid = (q, tenant, business) => Array.isArray(q.experiment_proposals) &&
  q.experiment_proposals.length === q.channels.filter(row => row.historical_capture_rate !== null).length &&
  new Set(q.experiment_proposals.map(p => p?.channel)).size === q.experiment_proposals.length &&
  q.experiment_proposals.every(p => p?.status === "blocked_before_execution" && p.action_type === "create_experiment@v1" &&
    q.channels.some(row => row.channel === p.channel && row.historical_capture_rate !== null) &&
    Array.isArray(p.blocking_reasons) && p.blocking_reasons.length === 2 && p.blocking_reasons.includes("owner_decision_authority_required") && p.blocking_reasons.includes("measurement_assignment_unverified") &&
    p.payload?.tenant_id === tenant && p.payload?.business_id === business && p.payload.audience_key === p.channel &&
    /^exp_[a-f0-9]{32}$/.test(p.payload.experiment_id) && /^[a-f0-9]{64}$/.test(p.payload.metadata?.historical_cohort_fingerprint) &&
    p.payload.experiment_id === "exp_" + p.payload.metadata.historical_cohort_fingerprint.slice(0, 32) &&
    p.payload.primary_metric === q.basis && p.payload.minimum_sample_size === 100 && p.payload.duration_days === 60 &&
    p.payload.subject_key === "lead" && Array.isArray(p.payload.overlap_keys) && p.payload.overlap_keys.length === 1 && p.payload.overlap_keys[0] === "lead_qualification:" + p.channel &&
    p.payload.metadata?.sample_basis === "operational_floor_not_power_calculation" &&
    p.payload.variants?.length === 2 && p.payload.variants[0]?.role === "control" && p.payload.variants[1]?.role === "treatment" &&
    p.payload.variants.every(v => v?.traffic_share === 0.5 && typeof v.name === "string") &&
    typeof p.payload.name === "string" && typeof p.payload.hypothesis === "string");
const qualificationValid = (q) => q?.basis === "canonical_lead_verified_capture_30d" && q.horizon_days === 30 &&
  typeof q.proof_available === "boolean" && Array.isArray(q.channels) && new Set(q.channels.map(row => row?.channel)).size === q.channels.length &&
  q.channels.every(row => row && typeof row.channel === "string" && row.channel && qualificationCounts(row) &&
    (row.historical_capture_rate === null || (q.proof_available && row.older_leads >= 20 && row.recent_leads >= 10 &&
      row.older_captures > 0 && row.recent_captures > 0 && row.unverified_money_leads === 0 &&
      Math.abs(row.older_captures / row.older_leads - row.recent_captures / row.recent_leads) <= 0.2000001 &&
      Number.isFinite(row.historical_capture_rate) && Math.abs(row.historical_capture_rate - row.recent_captures / row.recent_leads) <= 0.000051)));


const CALIBRATION_REASONS = {
  payment_proof_unavailable: "Недоступны подтверждения платёжной системы",
  creation_evidence_unavailable: "Не подтверждено своевременное создание части обращений",
  duplicate_customer_or_lead: "Повторяющиеся клиенты, обращения или разговоры нарушают независимость выборки",
  ambiguous_capture_evidence: "Есть неоднозначные оплаты или поздно полученные доказательства",
  sample_too_small: "Недостаточно зрелых обращений",
  class_balance_insufficient: "Недостаточно наблюдений обоих исходов",
  calibration_unstable: "Контрольная выборка не подтверждает устойчивость группового ориентира"
};
const calibrationValid = (q, observed) => {
  const c=q.calibration_readiness, h=30*86400000;
  if (c == null) return true; // Older readbacks are displayed as unavailable, never ready.
  if (!Number.isSafeInteger(observed)||observed<=4*h||c.basis!=="purged_group_verified_capture_30d" || c.observed_at_ms!==observed || c.horizon_days!==30 ||
      JSON.stringify(c.windows_ms)!==JSON.stringify([[observed-4*h,observed-3*h],[observed-2*h,observed-h]]) ||
      c.train_min!==100 || c.holdout_min!==50 || c.class_min!==10 || c.max_creation_delay_ms!==86400000 ||
      c.max_calibration_gap!==0.1 || c.max_interval_width!==0.2 || c.individual_prediction!==false ||
      c.outreach_authorized!==false || c.causality_proven!==false || c.prospective_validation!==false ||
      ![null,"creation_history_unavailable","scope_unverified"].includes(c.unavailable_reason) ||
      !Array.isArray(c.channels) || (c.unavailable_reason!==null && c.channels.length!==0) ||
      new Set(c.channels.map(row=>row?.channel)).size!==c.channels.length) return false;
  return c.channels.every(row=>{
    if (!row || typeof row.channel!=="string" || !row.channel || !Array.isArray(row.reasons) ||
        new Set(row.reasons).size!==row.reasons.length || !row.reasons.every(r=>Object.hasOwn(CALIBRATION_REASONS,r))) return false;
    const a=row.train_captures, n=row.train_leads, b=row.holdout_captures, m=row.holdout_leads;
    if (![a,n,b,m].every(x=>Number.isSafeInteger(x)&&x>=0)||a>n||b>m||
        row.reasons.includes("sample_too_small")!==(n<c.train_min||m<c.holdout_min)||
        row.reasons.includes("class_balance_insufficient")!==(Math.min(a,n-a,b,m-b)<c.class_min)||
        row.reasons.includes("payment_proof_unavailable")!==!q.proof_available) return false;
    const abstain=row.reasons.length>0;
    if (row.status!==(abstain?"abstain":"ready_for_group_validation")) return false;
    if (row.reasons.some(r=>r!=="calibration_unstable")) return [row.training_rate,row.holdout_rate,row.brier,row.calibration_gap,row.holdout_wilson_95,row.group_reference_rate].every(v=>v===null);
    const p=a/n, actual=b/m, z=1.959963984540054, denom=1+z*z/m;
    const center=actual+z*z/(2*m), margin=z*Math.sqrt((actual*(1-actual)+z*z/(4*m))/m);
    const lower=(center-margin)/denom, upper=(center+margin)/denom;
    const same=(x,y)=>Number.isFinite(x)&&Math.abs(x-y)<=1e-10;
    const interval=row.holdout_wilson_95;
    const unstable=Math.abs(p-actual)>c.max_calibration_gap||upper-lower>c.max_interval_width||p<lower||p>upper;
    return row.reasons.includes("calibration_unstable")===unstable && same(row.training_rate,p) && same(row.holdout_rate,actual) &&
      same(row.brier,actual*(1-p)**2+(1-actual)*p*p) && same(row.calibration_gap,Math.abs(p-actual)) &&
      Array.isArray(interval)&&interval.length===2&&interval.every(Number.isFinite)&&Math.abs(interval[0]-lower)<=0.000050000001&&Math.abs(interval[1]-upper)<=0.000050000001&&
      (abstain?row.group_reference_rate===null:same(row.group_reference_rate,p));
  });
};

function QualificationCalibration({proof}) {
  const pct=v=>Math.round(v*1000)/10+"%";
  const date=ms=>new Date(ms).toISOString().slice(0,10);
  return <section aria-label="Калибровочная проверка группового ориентира">
    <h4>Калибровочная проверка группового ориентира</h4>
    <p>Проверяем только группы обращений по каналу, а не вероятность покупки конкретного клиента. Не считаем отсутствие подтверждённой оплаты отказом. Никаких сообщений, рекламных расходов или автоматических решений.</p>
    {!proof || proof.unavailable_reason ? <p>Проверенные хронологические данные недоступны; ориентир не рассчитывается.</p> : <>
      <small>Обучающий период: {date(proof.windows_ms[0][0])} — {date(proof.windows_ms[0][1])} UTC; контрольный: {date(proof.windows_ms[1][0])} — {date(proof.windows_ms[1][1])} UTC. Между периодами 30 дней для завершения первых оплат. Минимумы выборки — инженерные ограничения, не гарантия качества.</small>
      {!proof.channels.length && <p>Нет зрелых групп для проверки.</p>}
      {proof.channels.map(row=><article className="timeline-row" key={row.channel}>
        <strong>{row.channel}</strong>
        <span>Обучение: {row.train_captures} из {row.train_leads}; контроль: {row.holdout_captures} из {row.holdout_leads} подтверждённых оплат.</span>
        {row.brier!==null && <small>Частота в обучении: {pct(row.training_rate)}; в контроле: {pct(row.holdout_rate)}; ошибка Брайера {row.brier.toFixed(4)}; расхождение {pct(row.calibration_gap)}; 95% интервал наблюдаемой частоты: {pct(row.holdout_wilson_95[0])} — {pct(row.holdout_wilson_95[1])}.</small>}
        {row.status==="ready_for_group_validation" ? <span>Групповой ориентир для последующей проверки: {pct(row.group_reference_rate)}. Проспективная проверка ещё не выполнена.</span> : <span>Оценка не выдаётся: {row.reasons.map(reason=>CALIBRATION_REASONS[reason]).join("; ")}.</span>}
      </article>)}
    </>}
  </section>;
}

const draftStatus = {draft: "Черновик", active: "Активен", paused: "Приостановлен",
  evaluated: "Оценён", completed: "Завершён", blocked: "Заблокирован", discarded: "Отменён"};
const reservesOverlap = (row) => ["draft", "active", "paused"].includes(row.status);
const persistedQualificationValid = (row) => row &&
  /^[a-f0-9]{64}$/.test(row.historical_cohort_fingerprint || "") &&
  row.experiment_id === "exp_" + row.historical_cohort_fingerprint.slice(0, 32) &&
  /^[a-f0-9]{64}$/.test(row.plan_fingerprint || "") && typeof row.name === "string" && row.name &&
  typeof row.hypothesis === "string" && row.hypothesis && typeof row.audience_key === "string" &&
  row.subject_key === "lead" && Object.hasOwn(draftStatus, row.status) && typeof row.current_cohort === "boolean" &&
  typeof row.owned_by_session === "boolean" &&
  (row.status === "discarded" ? row.assignment_count === 0 && row.result_count === 0 &&
    /^[a-f0-9]{64}$/.test(row.discard_receipt?.expected_plan_fingerprint || "") &&
    row.discard_receipt.expected_plan_fingerprint !== row.plan_fingerprint &&
    typeof row.discard_receipt?.decision_id === "string" && row.discard_receipt.decision_id &&
    typeof row.discard_receipt?.correlation_id === "string" && row.discard_receipt.correlation_id
    : row.discard_receipt === null) &&
  [row.assignment_count, row.result_count].every(v => Number.isSafeInteger(v) && v >= 0) &&
  row.sample_basis === "operational_floor_not_power_calculation" && row.minimum_sample_size === 100 && row.duration_days === 60 &&
  Array.isArray(row.overlap_keys) && row.overlap_keys.length === 1 && row.overlap_keys[0] === "lead_qualification:" + row.audience_key &&
  Array.isArray(row.variants) && row.variants.length === 2 && row.variants[0]?.role === "control" && row.variants[1]?.role === "treatment" &&
  row.variants.every(v => v?.traffic_share === 0.5 && typeof v.name === "string" && typeof v.variant_id === "string") &&
  new Set(row.variants.map(v => v.variant_id)).size === 2 &&
  Array.isArray(row.metrics) && row.metrics.length === 1 && row.metrics[0]?.metric_key === "canonical_lead_verified_capture_30d" &&
  row.metrics[0].direction === "increase" && row.metrics[0].minimum_detectable_effect === 0 && row.metrics[0].guardrail === false;
const exactSavedDraft = (row, proposal) => {
  const subject = proposal.payload;
  return row && row.owned_by_session && row.experiment_id === subject.experiment_id && row.status === "draft" &&
    row.assignment_count === 0 && row.result_count === 0 && row.name === subject.name &&
    row.hypothesis === subject.hypothesis && row.audience_key === subject.audience_key &&
    row.historical_cohort_fingerprint === subject.metadata.historical_cohort_fingerprint &&
    row.variants.every((v, i) => v.name === subject.variants[i].name &&
      v.role === subject.variants[i].role && v.traffic_share === subject.variants[i].traffic_share);
};

const canDiscard = (row) => row?.owned_by_session && row.status === "draft" && !row.assignment_count && !row.result_count;
const exactDiscard = (row, previous) => row?.owned_by_session && row.status === "discarded" &&
  row.experiment_id === previous.experiment_id && row.discard_receipt?.expected_plan_fingerprint === previous.plan_fingerprint &&
  row.name === previous.name && row.hypothesis === previous.hypothesis && row.audience_key === previous.audience_key &&
  row.historical_cohort_fingerprint === previous.historical_cohort_fingerprint &&
  row.variants.every((v, i) => v.variant_id === previous.variants[i].variant_id && v.name === previous.variants[i].name);

/** Only the canonical readback may establish that a historical proposal is saved. */
function QualificationDrafts({ apiBase, apiKey, tenantId, businessId, qualification, getJson, postJson }) {
  const [records, setRecords] = useState(null);
  const [confirmed, setConfirmed] = useState("");
  const [notice, setNotice] = useState("");
  const busy = useRef(false);
  const generation = useRef(0);
  const draftUrl = apiBase.replace(/\/$/, "") + commercialPath + "/qualification-experiments";
  const auth = useMemo(() => headersFor(apiKey), [apiKey]);
  const read = useCallback(async (epoch) => {
    const result = await getJson(draftUrl, auth);
    const rows = result?.experiments;
    if (result?.tenant_id !== tenantId || result?.business_id !== businessId || !Array.isArray(rows) ||
        new Set(rows.map(row => row?.experiment_id)).size !== rows.length ||
        rows.some(row => !persistedQualificationValid(row))) {
      throw Error("Сервер не подтвердил реестр экспериментов");
    }
    if (epoch === generation.current) setRecords(rows);
    return rows;
  }, [getJson, draftUrl, auth, tenantId, businessId]);
  useEffect(() => {
    const epoch = ++generation.current;
    setRecords(null); setConfirmed(""); setNotice("");
    void read(epoch).catch(() => { if (epoch === generation.current) setNotice("Реестр экспериментов недоступен. Сохранение отключено."); });
    return () => { ++generation.current; busy.current = false; };
  }, [read, qualification]);
  const save = async (proposal) => {
    if (busy.current || !records || confirmed !== proposal.payload.experiment_id) return;
    busy.current = true;
    const epoch = generation.current;
    const { experiment_id, metadata } = proposal.payload;
    const discardCount = records.filter(row => row.status === "discarded" && row.audience_key === proposal.channel).length;
    const actionId = "qualification-draft-" + metadata.historical_cohort_fingerprint + (discardCount ? "-after-discard-" + discardCount : "");
    setNotice("Сверяем и сохраняем только черновик…");
    setConfirmed("");
    try {
      // The exact scoped payload is re-derived on the server before signing. No activation.
      const result = await postJson(apiBase.replace(/\/$/, "") + "/actions/execute",
        { action_type: proposal.action_type, payload: { ...proposal.payload, draft_only: true } },
        { ...auth, "X-Action-ID": actionId, "X-Idempotency-Key": actionId });
      if (epoch !== generation.current) return;
      const rows = await read(epoch);
      const row = rows.find(item => item.experiment_id === experiment_id);
      if (epoch !== generation.current) return;
      if (result?.status !== "verified" || result?.details?.experiment_id !== experiment_id ||
          result?.details?.experiment_status !== "draft" || !exactSavedDraft(row, proposal) ||
          row.plan_fingerprint !== result.details.plan_fingerprint) throw Error("Ответ не совпал с реестром");
      setNotice("Черновик сохранён и подтверждён сервером. Не запущен.");
    } catch (reason) {
      // On an ambiguous response, inspect the durable record rather than blindly executing again.
      try {
        const rows = await read(epoch);
        if (epoch !== generation.current) return;
        const row = rows.find(item => item.experiment_id === experiment_id);
        const exact = exactSavedDraft(row, proposal);
        setNotice(exact
          ? "Черновик найден в реестре. Повторный запуск не нужен."
          : "Сохранение не подтверждено: план или факты исполнения не совпали. Обновите показатели.");
        if (!exact) setRecords(null);
      } catch {
        if (epoch === generation.current) { setRecords(null); setNotice("Результат неизвестен. Сначала обновите показатели."); }
      }
    } finally { if (epoch === generation.current) busy.current = false; }
  };
  const discard = async (previous) => {
    if (busy.current || !records || confirmed !== "discard:" + previous.experiment_id || !canDiscard(previous)) return;
    busy.current = true;
    const epoch = generation.current;
    const actionId = "qualification-discard-" + previous.plan_fingerprint;
    setConfirmed(""); setNotice("Проверяем и отменяем только неисполненный черновик…");
    try {
      const result = await postJson(apiBase.replace(/\/$/, "") + "/actions/execute",
        {action_type: "discard_experiment_draft@v1", payload: {tenant_id: tenantId, business_id: businessId,
          experiment_id: previous.experiment_id, expected_plan_fingerprint: previous.plan_fingerprint, confirmed_discard: true}},
        {...auth, "X-Action-ID": actionId, "X-Idempotency-Key": actionId});
      if (epoch !== generation.current) return;
      const row = (await read(epoch)).find(item => item.experiment_id === previous.experiment_id);
      if (epoch !== generation.current) return;
      if (result?.status !== "verified" || result?.details?.experiment_status !== "discarded"
          || result.details.experiment_id !== previous.experiment_id || !exactDiscard(row, previous)
          || result.details.plan_fingerprint !== row.plan_fingerprint || result.details.decision_id !== row.discard_receipt.decision_id
          || result.details.correlation_id !== row.discard_receipt.correlation_id) throw Error("Нет точного подтверждения отмены");
      setNotice("Черновик отменён и проверен в реестре. История сохранена.");
    } catch {
      try {
        const row = (await read(epoch)).find(item => item.experiment_id === previous.experiment_id);
        if (epoch !== generation.current) return;
        const exact = exactDiscard(row, previous);
        setNotice(exact ? "Отмена найдена в реестре. Повторять не нужно." : "Отмена не подтверждена. Сначала обновите показатели.");
        if (!exact) setRecords(null);
      } catch {
        if (epoch === generation.current) { setRecords(null); setNotice("Результат отмены неизвестен. Сначала обновите показатели."); }
      }
    } finally { if (epoch === generation.current) busy.current = false; }
  };
  return <section aria-label="Черновики экспериментов квалификации">
    <h4>Черновики экспериментов</h4>
    {notice ? <p role="status">{notice}</p> : null}
    {records?.map(row => <article key={row.experiment_id} className="timeline-row">
      <strong>{row.name} · {row.audience_key}</strong>
      <span>{row.status === "draft" && !row.assignment_count && !row.result_count ? "Сохранённый черновик (не запущен)" : "Текущий статус: " + draftStatus[row.status]}</span>
      <details>
        <summary>Проверить сохранённый план</summary>
        <p>{row.hypothesis}</p>
        <p>{row.variants.map(v => v.name + " — " + v.traffic_share * 100 + "%").join("; ")}.</p>
        <p>Показатель: доля обращений с подтверждённой оплатой за 30 дней. Минимум: {row.minimum_sample_size}; длительность: {row.duration_days} дней. Мощность теста не рассчитана.</p>
        <p>Подтверждённых записей о назначении вариантов: {row.assignment_count}; записей результатов: {row.result_count}. Эти количества не доказывают коммерческий эффект.</p>
        <p>{row.current_cohort ? "Исторический набор совпал при последней серверной проверке." : "Исторический набор изменился или доказательства недоступны. Этот план нельзя считать готовым к запуску."}</p>
        {row.status === "draft" && (row.assignment_count > 0 || row.result_count > 0) ? <p role="alert">Черновик содержит факты исполнения: состояние противоречиво. Запуск, отмена и повторное сохранение не разрешены.</p> : null}
        {row.status === "discarded" && <p>Отменённый черновик нельзя запустить; исходный план и решение об отмене сохранены.</p>}
        {canDiscard(row) && <button type="button" disabled={busy.current} onClick={() => setConfirmed("discard:" + row.experiment_id)}>Подготовить отмену черновика</button>}
        {confirmed === "discard:" + row.experiment_id && canDiscard(row) && <div>
          <p>Отменить этот неисполненный черновик? История сохранится, запуск будет заблокирован.</p>
          <button type="button" disabled={busy.current} onClick={() => void discard(row)}>Подтвердить отмену черновика</button>
          <button type="button" onClick={() => setConfirmed("")}>Не отменять</button>
        </div>}
      </details>
    </article>)}
    {records && !records.length ? <p>Сохранённых экспериментов нет.</p> : null}
    {qualification.experiment_proposals.map(proposal => {
      const id = proposal.payload.experiment_id;
      const already = records?.find(row => row.experiment_id === id);
      const competing = records?.find(row => row.experiment_id !== id && row.audience_key === proposal.channel && reservesOverlap(row));
      return <details key={id}>
        <summary>Проект эксперимента: {proposal.channel}</summary>
        <p>{proposal.payload.name}. {proposal.payload.hypothesis}</p>
        <p>{proposal.payload.variants.map(v => v.name + " — " + v.traffic_share * 100 + "%").join("; ")}.</p>
        <p>Показатель: доля обращений с подтверждённой оплатой за 30 дней. Операционный минимум — {proposal.payload.minimum_sample_size} наблюдений, окно эксперимента — {proposal.payload.duration_days} дней; мощность теста не рассчитана.</p>
        <p>Не запущен: требуется проверка назначения вариантов и измерения результата, затем авторизованное решение владельца. Прирост не доказан, рассылки и расходы не выполнялись.</p>
        {already?.status === "discarded" ? <p>Этот черновик отменён. Для нового плана требуется новый набор доказательств.</p> :
          already && !exactSavedDraft(already, proposal) ? <p role="alert">Сохранённый эксперимент отличается от предлагаемого черновика либо принадлежит другому владельцу или имеет факты исполнения. Повторное сохранение не разрешено.</p> : null}
        {competing && <p role="status">Для этого канала уже есть незавершённый эксперимент, сохраняющий ограничение пересечения. Новый черновик заблокирован до его штатного завершения или отмены неисполненного черновика.</p>}
        {!already && !competing && <button type="button" disabled={!records || busy.current} onClick={() => setConfirmed(id)}>Подготовить сохранение черновика</button>}
        {confirmed === id && !already && !competing && <div>
          <p>Сохранить этот проект без запуска и расходов?</p>
          <button type="button" disabled={busy.current} onClick={() => void save(proposal)}>Подтвердить сохранение черновика</button>
          <button type="button" onClick={() => setConfirmed("")}>Отмена</button>
        </div>}
      </details>;
    })}
  </section>;
}

function workKey() {
  const nonce = new Uint8Array(16);
  crypto.getRandomValues(nonce);
  return "lead-work-" + Array.from(nonce, (v) => v.toString(16).padStart(2, "0")).join("");
}

/** D1: lead work through DecisionCore + executor (sales_pipeline@v1 crm_* ops) into LeadRegistry. */
function LeadWorkControls({ lead, work, apiBase, auth, postJson, onDone, onUncertain, findFollowupApproval, readbackBlocked, growthSelection }) {
  const [assignee, setAssignee] = useState(lead.assignee && Object.hasOwn(work.assignees || {}, lead.assignee) ? lead.assignee : "");
  const [note, setNote] = useState("");
  const [followup, setFollowup] = useState("");
  // Only opaque identifiers are retained, never message text, recipient data or API keys.
  const scopeKey = ["crm-followup-v1", work.tenant_id, work.business_id, work.actor_id, lead.lead_id].map(encodeURIComponent).join(":");
  const [recovery, setRecovery] = useState(() => {
    try {
      const row = JSON.parse(sessionStorage.getItem(scopeKey) || "null");
      return /^lead-work-[a-f0-9]{32}$/.test(row?.key || "") && typeof row.approvalId === "string" && row.approvalId.length <= 200
        ? row : null;
    } catch { return null; }
  });
  const [stage, setStage] = useState(lead.sales_stage || "new");
  const [nextAt, setNextAt] = useState(() => leadLocalStart(lead.next_contact_at_ms, work.business_timezone));
  const [nextAction, setNextAction] = useState(growthSelection ? "clarify_need" : lead.next_contact_action || "review");
  const [status, setStatus] = useState(recovery ? "Предыдущую команду нужно сверить. Не создавайте повторно." : "");
  const [canPrepareNew, setCanPrepareNew] = useState(false);
  const pending = useRef(null);
  const followupPending = useRef(null);
  const checking = useRef(false);
  const sending = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const saveRecovery = (value) => {
    if (!mounted.current) return false;
    try {
      if (value) sessionStorage.setItem(scopeKey, JSON.stringify(value));
      else sessionStorage.removeItem(scopeKey);
      setRecovery(value);
      return true;
    } catch {
      if (value?.accepted) setRecovery(value);
      setStatus("Не удалось сохранить ключ запроса. Проверьте согласования, повторная отправка заблокирована."); return false;
    }
  };
  const checkFollowup = async (saved) => {
    if (checking.current) return;
    checking.current = true;
    try {
      const observed = await findFollowupApproval(saved.key, lead.lead_id, saved.approvalId, lead.channel);
      if (!mounted.current) return;
      if (observed?.approvalId) {
        const confirmed = { key: saved.key, approvalId: observed.approvalId, accepted: true };
        saveRecovery(confirmed);
        const approved = observed.status === "approved";
        const declined = ["rejected", "cancelled", "expired"].includes(observed.status);
        setCanPrepareNew(approved && observed.disposition === "delivered" || declined);
        if (observed.status === "requested") setStatus("Запрос передан в «Согласования». Сообщение не отправлено.");
        else if (approved && observed.disposition === "delivered") setStatus("Провайдер подтвердил приём сообщения. Это не подтверждение прочтения клиентом.");
        else if (approved && observed.disposition === "terminal_non_delivery") setStatus("Провайдер подтвердил окончательный отказ. Повтор требует сверки исходной заявки.");
        else if (declined) setStatus("Согласование завершено без одобрения. Можно подготовить новое сообщение; сервер проверит исходный запрос.");
        else if (observed.status === "approved") setStatus("Согласование подтверждено, приём сообщения провайдером ещё не подтверждён.");
        else setStatus("Согласование найдено, результат ещё не подтверждён.");
        return;
      }
    } catch { /* No new action on an unconfirmed read. */ }
    finally { checking.current = false; }
    if (!mounted.current) return;
    setCanPrepareNew(false);
    setStatus("Ключ сохранён для сверки, согласование пока не подтверждено. Проверьте очередь.");
  };
  const run = async (op, data) => {
    if (sending.current) return;
    if (readbackBlocked) { setStatus("Дождитесь актуального состояния лида или повторите чтение."); return; }
    sending.current = true;
    const revisionWork = ["crm_take", "crm_assign", "crm_note", "crm_stage", "crm_next"].includes(op);
    if (revisionWork) data = {...data, expected_updated_at_ms: lead.updated_at_ms};
    const signature = JSON.stringify([op, lead.lead_id, data]);
    const isFollowup = op === "crm_followup";
    const slot = isFollowup ? followupPending : pending;
    if (isFollowup && recovery && (recovery.accepted || slot.current?.key !== recovery.key || slot.current?.signature !== signature)) {
      sending.current = false; setStatus("Сначала проверьте предыдущую команду."); return;
    }
    if (!slot.current || slot.current.signature !== signature) slot.current = { signature, key: workKey() };
    const saved = { key: slot.current.key, approvalId: "", accepted: false };
    if (isFollowup && !saveRecovery(saved)) { sending.current = false; return; }
    try {
      const outcome = await postJson(apiBase.replace(/\/$/, "") + work.endpoint, {
        action_type: work.action_type,
        payload: { tenant_id: work.tenant_id, user_id: work.actor_id, business_id: work.business_id, channel: "web", op,
          arg: JSON.stringify({ lead_id: lead.lead_id, ...data }) },
      }, { ...auth, "X-Idempotency-Key": slot.current.key, "X-Action-ID": slot.current.key });
      if (!mounted.current) return;
      const resultStatus = String(outcome?.status || "").toLowerCase();
      const reason = outcome?.reason || outcome?.details?.guard_stage;
      if (isFollowup) {
        if (resultStatus === "blocked" && reason === "governance_rejected" && !recovery) {
          if (saveRecovery(null)) slot.current = null;
          setStatus("Команда отклонена правилами. Согласование не создано."); return;
        }
        const accepted = { ...saved, accepted: true };
        saveRecovery(accepted);
        setStatus("Проверяем фактическое состояние согласования.");
        await checkFollowup(accepted);
        return;
      }
      const receipt = outcome?.details?.lead;
      const expected = op === "crm_take" ? receipt?.assignee === work.actor_id : op === "crm_assign" ? receipt?.assignee === (data.assignee || null) :
        op === "crm_stage" ? receipt?.sales_stage === data.stage : op === "crm_note" ? true :
        (data.local_start === null ? receipt?.next_contact_at_ms === null : leadLocalStart(receipt?.next_contact_at_ms, data.timezone) === data.local_start) && receipt?.next_contact_action === data.next_contact_action;
      const verifiedWork = resultStatus === "verified" && receipt?.lead_id === lead.lead_id && Number.isSafeInteger(receipt.updated_at_ms) &&
        expected && (!revisionWork || receipt.updated_at_ms > data.expected_updated_at_ms);
      if (verifiedWork) {
        slot.current = null;
        setStatus("Сохранено.");
        onDone();
        return true;
      }
      if (revisionWork && !["blocked", "rejected"].includes(resultStatus)) {
        // A worker can persist the lead and lose its response. Never label that
        // outcome as "not saved", or issue a second write to recover it.
        setStatus("Результат команды неизвестен. Сверяем текущую карточку.");
        onUncertain();
      } else {
        setStatus(`Не сохранено: ${outcome?.reason || outcome?.status || "отказ"}`);
      }
      return false;
    } catch (reason) {
      if (!mounted.current) return;
      // Only a definitive rejection on the first attempt can clear its key.
      const http = Number(reason?.httpStatus || 0);
      if (isFollowup && !recovery && reason?.serverResponded === true && [400, 401, 403, 422].includes(http)) {
        if (saveRecovery(null)) slot.current = null;
        setStatus("Команда отклонена сервером. Внешнее действие не подтверждено.");
      } else if (revisionWork) {
        setStatus("Результат команды неизвестен. Сверяем текущую карточку.");
        onUncertain();
      } else setStatus("Результат неизвестен: " + (reason?.message || "ошибка сети") + ". Повтор использует тот же ключ.");
    } finally { sending.current = false; }
  };
  return (
    <div className="recovery-box" aria-label="Работа с лидом">
      {work.ops.includes("crm_followup") && ["telegram", "vk", "max"].includes(lead.channel) ? (
        <form onSubmit={(e) => { e.preventDefault(); if (followup.trim()) void run("crm_followup", { text: followup.trim() }); }}>
          <label>Сообщение в исходный диалог<textarea value={followup} maxLength={1000} required disabled={Boolean(recovery)}
            onChange={(e) => setFollowup(e.target.value)} /></label>
          <button type="submit" className="ghost" disabled={Boolean(recovery && (recovery.accepted || followupPending.current?.key !== recovery.key))}>Запросить согласование</button>
          {recovery ? <button type="button" className="ghost" onClick={() => void checkFollowup(recovery)}>Проверить очередь</button> : null}
          {canPrepareNew ? <button type="button" className="ghost" onClick={() => {
            if (saveRecovery(null)) { followupPending.current = null; setFollowup(""); setCanPrepareNew(false); setStatus(""); }
          }}>Подготовить новое сообщение</button> : null}
        </form>
      ) : null}
      {work.ops.includes("crm_take") ? <>
      <p>Ответственный: {lead.assignee || "не назначен"} · Следующий контакт: {leadLocalStart(lead.next_contact_at_ms, work.business_timezone).replace("T", " ") || "не задан"} {lead.next_contact_at_ms ? "("+work.business_timezone+") · "+(NEXT_ACTION_TITLE[lead.next_contact_action] || "Действие не указано") : ""}</p>
      <button type="button" className="primary" onClick={() => void run("crm_take", {})}>Взять в работу</button>
      <form onSubmit={(e) => { e.preventDefault(); void run("crm_assign", { assignee: assignee.trim() }); }}>
        <label>Ответственный сотрудник<select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
          <option value="">Снять ответственного</option>
          {Object.entries(work.assignees || {}).map(([id, roles]) => <option key={id} value={id}>{id} · {roles.join(", ")}</option>)}
        </select></label>
        <button type="submit" className="ghost">Назначить</button>
      </form>
      <form onSubmit={(e) => { e.preventDefault(); if (note.trim()) void run("crm_note", { note: note.trim() }).then(ok => { if (ok) setNote(""); }); }}>
        <label>Заметка (без контактов и секретов)<textarea value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} /></label>
        <button type="submit" className="ghost">Сохранить заметку</button>
      </form>
      <label>Этап<select value={stage} onChange={(e) => setStage(e.target.value)}>
        {work.stages.map((s) => <option key={s} value={s}>{STAGE_TITLE[s] || s}</option>)}</select></label>
      <button type="button" className="ghost" onClick={() => void run("crm_stage", { stage })}>Сменить этап</button>
      {TERMINAL_LEAD.has(lead.sales_stage) ? <p>План следующего контакта закрыт. Чтобы запланировать новое действие, сначала откройте обращение.</p> :
      <form onSubmit={(e) => { e.preventDefault(); if(nextAt) void run("crm_next", { local_start: nextAt, timezone: work.business_timezone, next_contact_action: nextAction, ...(growthSelection ? {growth_review:growthSelection} : {}) }); }}>
        <label>Следующий контакт ({work.business_timezone || "часовой пояс недоступен"})<input type="datetime-local" value={nextAt} onChange={(e) => setNextAt(e.target.value)} /></label>
        {growthSelection && <p>Планирование разбора по сохранённой гипотезе. Сообщение клиенту не отправляется.</p>}
        <label>Что сделать<select value={nextAction} disabled={Boolean(growthSelection)} onChange={e=>setNextAction(e.target.value)}>{Object.entries(NEXT_ACTION_TITLE).map(([id,title])=><option key={id} value={id}>{title}</option>)}</select></label>
        <button type="submit" className="ghost" disabled={!nextAt || !work.business_timezone || readbackBlocked}>{growthSelection ? "Запланировать по гипотезе" : "Запланировать"}</button>
        <button type="button" className="ghost" disabled={!lead.next_contact_at_ms || !work.business_timezone || readbackBlocked} onClick={()=>void run("crm_next",{local_start:null,timezone:work.business_timezone,next_contact_action:null})}>Снять план</button>
        <small>Это локальный план владельца. Сообщение не отправляется автоматически.</small>
      </form>}
      </> : null}
      {status ? <p role="status">{status}</p> : null}
    </div>
  );
}

function LeadNotesHistory({lead, work, endpoint, auth, getJson, disabled, onRefresh}) {
  const [view,setView]=useState(null), [error,setError]=useState(""), [busy,setBusy]=useState(false);
  const mounted=useRef(true), inflight=useRef(false);
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  const read=async(page)=>{
    if(disabled||inflight.current)return;
    inflight.current=true;setBusy(true);setError("");
    try{
      const query=new URLSearchParams({notes_for:lead.lead_id,notes_page:String(page),notes_revision:String(lead.updated_at_ms)});
      const row=await getJson(endpoint+"/leads?"+query,auth);
      if(!mounted.current)return;
      if(row?.tenant_id!==work.tenant_id||row.business_id!==work.business_id||row.lead_id!==lead.lead_id||row.note_revision!==lead.updated_at_ms||row.page!==page||
        typeof row.more!=="boolean"||!Array.isArray(row.notes)||row.notes.length>20||(row.more&&row.notes.length!==20)||
        row.notes.some(n=>typeof n?.text!=="string"||!Number.isSafeInteger(n.at_ms)||n.at_ms<0||!(n.by===null||typeof n.by==="string")))throw Error("Сервер не подтвердил страницу истории");
      setView(row);
    }catch(reason){if(mounted.current){setView(null);setError("История не подтверждена. Обновите карточку перед чтением: "+(reason?.message||"ошибка сервера"));}}
    finally{inflight.current=false;if(mounted.current)setBusy(false);}
  };
  const rows=error?[]:view?.notes||lead.notes||[];
  return <section className="recovery-box" aria-label="История заметок обращения">
    <h4>История заметок обращения</h4>
    {!view&&!error&&<p>Последние пять записей. Полная история доступна отдельно, в том числе у закрытых обращений.</p>}
    {rows.length>0?<ul>{rows.map((n,i)=><li key={i}><small>{new Date(n.at_ms).toLocaleString("ru-RU")} · {n.by||"—"}:</small> {n.text}</li>)}</ul>:!error?<p>Нет заметок на этой странице.</p>:null}
    {error?<><p role="alert">{error}</p><button type="button" className="ghost" disabled={disabled||busy} onClick={onRefresh}>Обновить карточку</button></>:view?<>
      <p>Страница {view.page+1}{view.more?" · есть более ранние записи":" · конец истории"}.</p>
      <button type="button" className="ghost" disabled={disabled||busy||view.page===0} onClick={()=>void read(view.page-1)}>Назад</button>
      <button type="button" className="ghost" disabled={disabled||busy||!view.more} onClick={()=>void read(view.page+1)}>Далее</button>
    </>:<button type="button" className="ghost" disabled={disabled||busy} onClick={()=>void read(0)}>Показать всю историю</button>}
  </section>;
}

const ORDER_COST_LABELS = {acquisition:"Привлечение клиента",fulfilment:"Исполнение заказа",psp_fee:"Комиссия оплаты",tax:"Налоги по заказу",overhead:"Распределённые общие расходы",other:"Другие расходы"};
const COST_EXPENSE_TYPES = {acquisition:["marketing"],fulfilment:["operations","payroll"],psp_fee:["operations"],tax:["tax"],overhead:["operations","payroll","tools"],other:["other"]};
const COST_KEYS=Object.keys(ORDER_COST_LABELS);
const validExpenseOptions=(rows,limit)=>Array.isArray(rows)&&rows.length<=limit&&new Set(rows.map(e=>e?.expense_id)).size===rows.length&&rows.every(e=>typeof e?.expense_id==="string"&&!!e.expense_id&&typeof e.category==="string"&&typeof e.currency==="string"&&typeof e.amount==="string"&&/^\d+(?:\.\d+)?$/.test(e.amount));
const validOwnerCostStatement = (v,row,order,tenantId,businessId) => {
  if(v===undefined)return true;
  if(!v || v.action?.tenant_id!==tenantId || v.action?.business_id!==businessId || typeof v.action.actor_id!=="string" || !v.action.actor_id || v.independent_profit_verified!==false || typeof v.current!=="boolean" ||
    !(v.anchor===null || /^[a-f0-9]{64}$/.test(v.anchor)) || !(v.statement_id===null&&v.statement_decision_id===null&&v.inputs===null || typeof v.statement_id==="string"&&!!v.statement_id&&typeof v.statement_decision_id==="string"&&v.statement_decision_id.startsWith("api-command:"+tenantId+":")) || !Array.isArray(v.available_expenses)||v.available_expenses.length>100) return false;
  if(!validExpenseOptions(v.available_expenses,100))return false;
  if(v.expense_selection!==undefined && (!validExpenseOptions(v.expense_selection,60)||v.expense_selection.some(e=>e.currency!==order.currency)))return false;
  if(v.expense_catalog!==undefined){const c=v.expense_catalog;
    if(!c||!COST_KEYS.includes(c.kind)||!Number.isSafeInteger(c.page)||c.page<0||!Number.isSafeInteger(c.total)||c.total<0||!/^[a-f0-9]{64}$/.test(c.revision)||
       v.available_expenses.length!==Math.min(100,Math.max(0,c.total-c.page*100))||v.available_expenses.some(e=>e.currency!==order.currency||!COST_EXPENSE_TYPES[c.kind].includes(e.category)))return false;
  }
  if(v.inputs===null)return !v.current&&v.owner_cost_minor===null&&v.owner_attested_contribution_minor===null;
  const ids=new Set();let total=0;
  if(Object.keys(v.inputs).length!==COST_KEYS.length||!COST_KEYS.every(k=>Object.hasOwn(v.inputs,k)&&(v.inputs[k]===null||Array.isArray(v.inputs[k])&&v.inputs[k].length<=10&&v.inputs[k].every(e=>{if(typeof e.expense_id!=="string"||!e.expense_id||ids.has(e.expense_id)||!Number.isSafeInteger(e.amount_minor)||e.amount_minor<=0||!Number.isSafeInteger(e.updated_at_ms))return false;ids.add(e.expense_id);total+=e.amount_minor;return true;}))))return false;
  const costs=v.current&&COST_KEYS.every(k=>v.inputs[k]!==null)?total:null;
  return v.owner_cost_minor===costs&&v.owner_attested_contribution_minor===(row.current_payment_eligible&&row.verified&&costs!==null?order.amount_minor-costs:null);
};
function OwnerCostStatementPanel({statement,order,money,busy,onConfirm,onReadPage}){
  const [draft,setDraft]=useState(()=>Object.fromEntries(COST_KEYS.map(k=>[k,statement.inputs?.[k]===null||!statement.inputs?null:statement.inputs[k].map(x=>({expense_id:x.expense_id}))])));
  const [prepared,setPrepared]=useState(false);
  const [pages,setPages]=useState({}),[pageBusy,setPageBusy]=useState(null),[catalogNotice,setCatalogNotice]=useState("");
  const known=useRef(new Map(statement.available_expenses.map(e=>[e.expense_id,e]))),pageOperation=useRef(null),mounted=useRef(true);
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  const loadPage=async(kind,page)=>{
    if(busy||pageOperation.current)return;
    const token={};pageOperation.current=token;setPageBusy(kind);setPrepared(false);setCatalogNotice("");
    try{
      let value=await onReadPage(kind,page);
      if(!mounted.current||pageOperation.current!==token)return;
      if(page>0&&pages[kind]&&pages[kind].expense_catalog.revision!==value.expense_catalog.revision){
        value=await onReadPage(kind,0);
        if(!mounted.current||pageOperation.current!==token)return;
        setCatalogNotice("Список расходов изменился. Возвращаемся к первой странице.");
      }
      for(const expense of value.available_expenses)known.current.set(expense.expense_id,expense);
      setPages(current=>({...current,[kind]:value}));
    }catch(error){if(mounted.current)setCatalogNotice("Каталог расходов не подтверждён: "+(error?.message||"повторите чтение"));}
    finally{if(pageOperation.current===token){pageOperation.current=null;if(mounted.current)setPageBusy(null);}}
  };
  const change=(k,value)=>{setPrepared(false);setDraft(x=>({...x,[k]:value}));};
  const rowChange=(k,i,value)=>change(k,draft[k].map((x,j)=>i===j?value:x));
  const minor=(text)=>{if(typeof text!=="string"||!(order.currency==="XTR"?/^\d{1,12}$/:/^\d{1,10}(?:[.,]\d{1,2})?$/).test(text))return null;const [whole,fraction=""]=text.replace(",",".").split(".");const value=order.currency==="XTR"?Number(whole):Number(whole)*100+Number(fraction.padEnd(2,"0"));return value>0&&value<1e12?value:null;};
  const normalize=()=>Object.fromEntries(COST_KEYS.map(k=>[k,draft[k]===null?null:draft[k].map(x=>x.expense_id?{expense_id:x.expense_id}:{receipt_ref:x.receipt_ref,amount_minor:minor(x.amount)})]));
  const refs=()=>[...new Set(Object.values(draft).flatMap(rows=>(rows||[]).map(x=>x.expense_id).filter(Boolean)))].map(id=>known.current.get(id)).filter(Boolean);
  const chosen=Object.values(draft).flatMap(rows=>(rows||[]).map(x=>x.expense_id).filter(Boolean));
  const valid=new Set(chosen).size===chosen.length&&COST_KEYS.every(k=>draft[k]===null||draft[k].every(x=>x.expense_id&&(known.current.has(x.expense_id)||statement.inputs?.[k]?.some(row=>row.expense_id===x.expense_id))||typeof x.receipt_ref==="string"&&/^[A-Za-z0-9._:-]{1,200}$/.test(x.receipt_ref)&&minor(x.amount)!==null));
  return <section className="conversion-readiness" aria-label="Расходы по заказу и оценка маржи">
    <h4>Расходы по заказу и оценка маржи</h4><p>Здесь только классификация фактических расходов владельцем. Деньги не списываются. Независимая прибыль не подтверждена.</p>
    {statement.statement_id&&<p>{statement.current?"Состав расходов сохранён.":"Запись сохранена как история, текущие доказательства изменились."}</p>}
    <p>Подтверждённая владельцем сумма расходов: {statement.owner_cost_minor===null?"не установлена":money(statement.owner_cost_minor,order.currency)}.</p>
    <p>Маржа по подтверждённым владельцем затратам: {statement.owner_attested_contribution_minor===null?"не установлена":money(statement.owner_attested_contribution_minor,order.currency)}. Не независимая прибыль.</p>
    {statement.inputs&&<ul>{COST_KEYS.map(k=><li key={k}>{ORDER_COST_LABELS[k]}: {statement.inputs[k]===null?"неизвестно":statement.inputs[k].length?money(statement.inputs[k].reduce((n,x)=>n+x.amount_minor,0),order.currency):"явно 0"}</li>)}</ul>}
    {!statement.anchor?<p>Нет точного факта оплаты и исполнения для новой классификации.</p>:<form onSubmit={e=>{e.preventDefault();if(!valid||busy||pageBusy)return;if(!prepared){setPrepared(true);return;}void onConfirm({order_id:order.order_id,anchor:statement.anchor,expected_statement_id:statement.statement_id,costs:normalize(),confirmed:true},refs());}}>
      {COST_KEYS.map(k=><fieldset key={k} disabled={busy}><legend>{ORDER_COST_LABELS[k]}</legend><label>Состояние затрат<select value={draft[k]===null?"unknown":draft[k].length?"evidence":"zero"} onChange={e=>change(k,e.target.value==="unknown"?null:e.target.value==="zero"?[]:[{}])}><option value="unknown">Не знаю</option><option value="zero">Точно 0, подтверждаю</option><option value="evidence">Есть фактические расходы</option></select></label>
        {!!draft[k]?.length&&<div aria-label={"Каталог расходов: "+ORDER_COST_LABELS[k]}>
          {!pages[k]?<button type="button" className="ghost" disabled={Boolean(pageBusy)} onClick={()=>void loadPage(k,0)}>Показать все расходы</button>:<>
            <p>Страница {pages[k].expense_catalog.page+1} из {Math.max(1,Math.ceil(pages[k].expense_catalog.total/100))}; всего {pages[k].expense_catalog.total}.</p>
            <button type="button" className="ghost" disabled={Boolean(pageBusy)||pages[k].expense_catalog.page===0} onClick={()=>void loadPage(k,pages[k].expense_catalog.page-1)}>Назад</button>
            <button type="button" className="ghost" disabled={Boolean(pageBusy)||(pages[k].expense_catalog.page+1)*100>=pages[k].expense_catalog.total} onClick={()=>void loadPage(k,pages[k].expense_catalog.page+1)}>Далее</button>
            <button type="button" className="ghost" disabled={Boolean(pageBusy)} onClick={()=>void loadPage(k,0)}>Обновить список</button>
          </>}
        </div>}
        {draft[k]?.map((entry,i)=>{const available=(pages[k]?.available_expenses||statement.available_expenses).filter(e=>e.currency===order.currency&&COST_EXPENSE_TYPES[k].includes(e.category));const previous=statement.inputs?.[k]?.find(x=>x.expense_id===entry.expense_id);const retained=known.current.get(entry.expense_id);return <div key={i}><label>Запись расхода<select value={entry.expense_id|| (entry.receipt_ref!==undefined?"new":"")} onChange={e=>rowChange(k,i,e.target.value==="new"?{receipt_ref:"",amount:""}:e.target.value?{expense_id:e.target.value}:{})}><option value="">Выберите запись</option><option value="new">Записать фактический расход</option>{(retained||previous)&&!available.some(e=>e.expense_id===entry.expense_id)&&<option value={entry.expense_id}>{entry.expense_id} · {retained?retained.amount+" "+retained.currency:money(previous.amount_minor,order.currency)}</option>}{available.map(e=><option key={e.expense_id} value={e.expense_id}>{e.expense_id} · {e.amount} {e.currency}</option>)}</select></label>
          {entry.receipt_ref!==undefined&&<><label>Идентификатор документа (без персональных данных)<input value={entry.receipt_ref} onChange={e=>rowChange(k,i,{...entry,receipt_ref:e.target.value})} maxLength={200}/></label><label>Сумма {order.currency}<input inputMode="decimal" value={entry.amount} onChange={e=>rowChange(k,i,{...entry,amount:e.target.value})}/></label></>}
          {draft[k].length>1&&<button type="button" className="ghost" onClick={()=>change(k,draft[k].filter((_,j)=>j!==i))}>Убрать запись</button>}</div>;})}
        {!!draft[k]?.length&&draft[k].length<10&&<button type="button" className="ghost" onClick={()=>change(k,[...draft[k],{}])}>Добавить запись</button>}
      </fieldset>)}
      {catalogNotice&&<p role="status">{catalogNotice}</p>}
      {prepared&&<p>Подтверждение фиксирует только заявленную классификацию. «Не знаю» не считается нулём.</p>}
      <button type="submit" disabled={busy||Boolean(pageBusy)||!valid}>{prepared?"Подтвердить расходы по заказу":"Подготовить подтверждение расходов"}</button>
    </form>}
  </section>;
}

/** Owner-side read/write journey; every money and delivery statement comes from canonical server owners. */
const micros = value => {
  if (typeof value !== "string" || !/^\d+$/.test(value)) return "не подтверждено";
  const s=value.padStart(7,"0"), fraction=s.slice(-6).replace(/0+$/,"");
  return s.slice(0,-6)+(fraction ? ","+fraction : "");
};

function AdvertisingReconciliation({report, tenantId, businessId}) {
  const r=report.advertising_reconciliation;
  const valid=r && r.tenant_id===tenantId && r.business_id===businessId && r.cost_coverage_complete===false && r.cost_allocated===false && r.roas===null && r.profit_minor===null && Array.isArray(r.rows) && r.observed_cost_micros_by_currency;
  return <section aria-label="Сверка рекламных расходов">
    <h4>Подтверждённые денежные наблюдения — отдельно</h4>
    <p>Получение денег по данным платёжной системы, без привязки к рекламному источнику:</p>
    <ul>{Object.entries(report.verified_gross_captured_minor_by_currency||{}).map(([currency,value])=><li key={currency}>{(Number.isSafeInteger(value) && value>=0 || typeof value==="string" && /^\d+$/.test(value))?`${value} мин. ед. ${currency}`:"Сумма требует точной сверки"}</li>)}</ul>
    <p>Расходы площадки: наблюдаемые отчётные дни и кампании, с НДС; полное покрытие не доказано. Не распределяем расходы на продукты, даже при наблюдаемой связи объявления и промо.</p>
    {!valid ? <p>Сверка расходов недоступна.</p> : r.status==="no_confirmed_source" ? <p>Нет подтверждённых наблюдений расходов площадки.</p> : <>
      <ul>{Object.entries(r.observed_cost_micros_by_currency).map(([currency,value])=><li key={currency}>Наблюдаемые расходы {micros(value)} {currency}</li>)}</ul>
      <ul>{Object.entries(r.legacy_cost_micros_by_currency||{}).map(([currency,value])=><li key={currency}>Историческое наблюдение без строгой проверки источника {micros(value)} {currency} (не входит в подтверждённые расходы)</li>)}</ul>
      <p>Последние наблюдения по кабинетам и дням ({r.rows.length} из {r.observed_receipt_count}). Исправленное наблюдение заменяет прежнюю сумму за тот же день и кампанию, а не прибавляется.</p>
      <ul>{r.rows.map(row=><li key={row.receipt_id}>{row.provider} · {row.account_id} · Кампания {row.campaign_id} · {row.report_date} · {micros(row.cost_micros)} {row.currency} · наблюдение {row.observed_at}<br/><small>Квитанция наблюдения {row.receipt_id}; ID аккаунта {row.client_id}</small><br/>
        {{unique_observed_publication_candidate:"Наблюдаемая связь объявления и промо (не атрибуция расходов)",ambiguous_or_partial:"Неоднозначная или неполная связь",unmapped:"Связь с промо не установлена",mapping_unavailable:"История публикаций недоступна",legacy_provenance_unverified:"Историческое наблюдение без строгой проверки источника"}[row.binding_status]||"Связь не подтверждена"}
        {(row.promotion_candidates||[]).map(p=><span key={p.promotion_id}> · Промо {p.promotion_id}: {p.commercial_scope?.offering_id||(p.commercial_scope?.offering_ids||[]).join(", ")||"без отдельного продукта"}{p.commercial_scope?.direction_id?" / "+p.commercial_scope.direction_id:""}</span>)}</li>)}</ul>
    </>}
    <p>Прибыль и ROAS недоступны: нет полного покрытия расходов, доказанной связи оплаты с продуктом и источником, себестоимости, налогов и комиссий.</p>
  </section>;
}

export function CommercialSalesWorkspace({
  apiBase, apiKey, tenantId, businessId, getJson, initialGetJson = getJson, postJson, findFollowupApproval
}) {
  const endpoint = apiBase.replace(/\/$/, "") + commercialPath;
  const auth = useMemo(() => headersFor(apiKey), [apiKey]);
  const [orders, setOrders] = useState([]);
  const [reconciliationSnapshot, setReconciliation] = useState(null);
  const reconciliation = reconciliationSnapshot?.auth === auth && reconciliationSnapshot.tenantId === tenantId && reconciliationSnapshot.businessId === businessId ? reconciliationSnapshot.value : null;
  const reconciliationGeneration = useRef(0);
  const [reportSnapshot, setReport] = useState(null);
  const reportScope = JSON.stringify([apiBase, apiKey, tenantId, businessId]);
  const report = reportSnapshot?.scope === reportScope ? reportSnapshot.value : null;
  const [reportFilter, setReportFilter] = useState("");
  const reportGeneration = useRef(0), reportWanted = useRef(null);
  const loadReport = useCallback(async () => {
    const generation = ++reportGeneration.current;
    reportWanted.current = reportScope;
    setReport({scope: reportScope, value: {pending: true}});
    try {
      const result = await getJson(endpoint + "/funnel-metrics", auth);
      if (generation !== reportGeneration.current) return;
      if (result?.tenant_id !== tenantId || result?.business_id !== businessId || !result.first_party_attribution?.owner_recorded_only ||
          !Array.isArray(result.first_party_attribution.money) || !Array.isArray(result.first_party_attribution.funnels)) {
        throw new Error("нет подтверждённого отчёта");
      }
      setReportFilter(previous => result.first_party_attribution.money.some(row => row.offering_id === previous) ? previous : "");
      setReport({scope: reportScope, value: result});
    } catch {
      if (generation === reportGeneration.current) setReport({scope: reportScope, value: {error: "нет свежего подтверждённого чтения; прежние суммы скрыты"}});
    }
  }, [getJson, endpoint, auth, tenantId, businessId, reportScope]);
  const [growthReview, setGrowthReview] = useState(null);
  const [matureConfirm, setMatureConfirm] = useState("");
  const [growthSelection, setGrowthSelection] = useState(null);
  const reviewGeneration = useRef(0);
  const [leads, setLeads] = useState([]);
  const [leadWork, setLeadWork] = useState(null);
  const [programs, setPrograms] = useState([]);
  const [offeringCatalog,setOfferingCatalog]=useState(null);
  const offeringPage=offeringCatalog?.scope===reportScope?offeringCatalog:null;
  const offerings=offeringPage?.items??EMPTY_OFFERINGS;
  const [offeringsUnavailable,setOfferingsUnavailable]=useState(false);
  const [offerPageBusy,setOfferPageBusy]=useState(false),[offerPageNotice,setOfferPageNotice]=useState("");
  const offeringRead=useRef(0),offeringReadLock=useRef(false);
  const [selectedLead, setSelectedLead] = useState("");
  const [selectedProgram, setSelectedProgram] = useState("");
  const [selectedOffer, setSelectedOffer] = useState("");
  const [offers, setOffers] = useState([]);
  const [quoteBusy, setQuoteBusy] = useState(false);
  const [checkoutLinks, setCheckoutLinks] = useState({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [enrollmentChecks,setEnrollmentChecks] = useState({});
  const enrollmentLock = useRef(null);
  const [baseBusy, setBusy] = useState(false);
  const [costBusy,setCostBusy]=useState(false);
  const busy=baseBusy||costBusy||offerPageBusy;
  const [costSnapshot,setCostSnapshot]=useState(null);
  const pendingCost=useRef(null),costOperation=useRef(null);
  const costAttempt=costSnapshot?.auth===auth&&costSnapshot.tenantId===tenantId&&costSnapshot.businessId===businessId?costSnapshot:null;
  const setCostAttempt=value=>{pendingCost.current=value;setCostSnapshot(value);};
  const [loaded, setLoaded] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [focusedLead, setFocusedLead] = useState("");
  const [leadContext, setLeadContext] = useState(null);
  const [leadContextError, setLeadContextError] = useState("");
  const contextGeneration = useRef(0);
  // Reuse the same key after an ambiguous network failure. No blind second order.
  const pendingRequest = useRef(null);
  // Concurrent initial load and explicit refresh must not overwrite newer verified server data.
  const refreshGeneration = useRef(0);

  const refresh = useCallback(async (signal, initial = false) => {
    if (!apiKey) return;
    const generation = ++refreshGeneration.current;
    ++offeringRead.current;offeringReadLock.current=false;setOfferPageBusy(false);setOfferPageNotice("");
    // Any earlier attribution response is stale after a global refresh or owner operation.
    ++reportGeneration.current;
    const refreshReport = reportWanted.current === reportScope;
    if (refreshReport) setReport({scope: reportScope, value: {pending: true}});
    ++reviewGeneration.current;
    ++contextGeneration.current;
    ++reconciliationGeneration.current;
    setReconciliation(null);
    setLeadContext(null);
    setGrowthReview(null);
    const isCurrent = () => !signal?.aborted && generation === refreshGeneration.current;
    setBusy(true);
    setError("");
    try {
      const [data, leadResponse, programResponse, serviceResponse] = await Promise.all([
        getJson(endpoint + "/orders", auth),
        getJson(endpoint + "/leads", auth),
        (initial ? initialGetJson : getJson)(apiBase.replace(/\/$/, "") + "/business-workspace/programs", auth).catch(() => null),
        (initial ? initialGetJson : getJson)(endpoint + "/services", auth).catch(() => null),
      ]);
      if (!isCurrent()) return;
      if (!Array.isArray(data?.orders) || !data.orders.every(receiptIsOrder)) {
        throw new Error("Сервер вернул непроверенные суммы или счета");
      }
      if (!Array.isArray(leadResponse?.leads) ||
          leadResponse.leads.some((lead) => !lead.lead_id || !lead.customer_id ||
            !lead.conversation_id || !lead.channel)) {
        throw new Error("Некорректная история обращений");
      }
      const servicePage=readOfferingPage(serviceResponse,tenantId,businessId,0);
      if (!Array.isArray(programResponse?.programs) && !servicePage) throw new Error("Каталог предложений недоступен");
      setOfferingsUnavailable(!servicePage);
      setOfferingCatalog(servicePage?{...servicePage,scope:reportScope}:null);
      setSelectedProgram(current=>current.startsWith("offering:")&&!servicePage?.items.some(o=>"offering:"+o.id===current)?"":current);
      setOrders(data.orders);
      setLeads(leadResponse.leads);
      setLeadWork(leadResponse.work && Array.isArray(leadResponse.work.stages) ? leadResponse.work : null);
      setPrograms((programResponse?.programs || []).filter((item) =>
        item?.id && item.status === "active" && item.access_mode === "paid"));
      setLoaded(true);
      if (refreshReport) await loadReport();
    } catch (reason) {
      if (isCurrent()) {
        if (refreshReport) setReport({scope: reportScope, value: {error: "обновление кабинета не подтверждено; прежние суммы скрыты"}});
        setError("Не удалось прочитать канонические данные: " +
          (reason?.message || "ошибка сети") + ". Повторите чтение перед новым действием.");
        setLoaded(false);
      }
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }, [apiBase, apiKey, auth, endpoint, getJson, initialGetJson, tenantId, businessId, reportScope, loadReport]);

  useEffect(() => {
    const controller = new AbortController();
    reportGeneration.current++;
    reportWanted.current = null;
    ++reconciliationGeneration.current;
    setReconciliation(null);
    setReport(null);
    setReportFilter("");
    setOrders([]);
    setLeads([]);
    setPrograms([]);
    ++offeringRead.current;offeringReadLock.current=false;setOfferPageBusy(false);setOfferPageNotice("");
    setOfferingCatalog(null);setOfferingsUnavailable(false);
    setSelectedLead("");
    setSelectedProgram("");
    setSelectedOffer("");
    setOffers([]);
    setSelectedId("");
    setCheckoutLinks({});
    setFocusedLead("");
    setLeadContext(null);
    setLeadContextError("");
    setLoaded(false);
    pendingRequest.current = null;
    enrollmentLock.current=null;setEnrollmentChecks({});setNotice("");setError("");
    pendingCost.current=null;costOperation.current=null;setCostSnapshot(null);setCostBusy(false);
    if (apiKey) void refresh(controller.signal, true);
    return () => {
      reportGeneration.current++;
      ++reconciliationGeneration.current;
      controller.abort();
      ++refreshGeneration.current;
      ++offeringRead.current;offeringReadLock.current=false;
      ++reviewGeneration.current;
      ++contextGeneration.current;
    };
  }, [apiKey, refresh]);

  const changeOfferingPage=async(next)=>{
    if(!loaded||busy||offeringReadLock.current||!offeringPage||next<0||next>MAX_OFFERING_PAGE||
        next===offeringPage.page||next*OFFERING_PAGE_SIZE>=offeringPage.total)return;
    const generation=++offeringRead.current;
    const current=()=>generation===offeringRead.current;
    const read=async page=>{
      const response=await getJson(endpoint+"/services"+(page?"?offer_page="+page:""),auth);
      const result=readOfferingPage(response,tenantId,businessId,page);
      if(!result)throw Error("Некорректная страница каталога");
      return result;
    };
    offeringReadLock.current=true;setOfferPageBusy(true);setOfferPageNotice("");
    // Hide unverified selections while reading the requested canonical page.
    setOfferingCatalog({...offeringPage,items:[]});
    setSelectedProgram(value=>value.startsWith("offering:")?"":value);
    try {
      let result=await read(next);
      if(!current())return;
      if(result.revision!==offeringPage.revision||result.total!==offeringPage.total){
        if(next!==0)result=await read(0);
        if(!current())return;
        setOfferPageNotice("Каталог изменился. Показана первая актуальная страница; выберите предложение заново.");
      }
      setOfferingCatalog({...result,scope:reportScope});setOfferingsUnavailable(false);
    }catch{
      if(current()){setOfferingCatalog(null);setOfferingsUnavailable(true);}
    }finally{
      if(current()){offeringReadLock.current=false;setOfferPageBusy(false);}
    }
  };

  useEffect(() => {
    let active = true;
    setOffers([]);
    setSelectedOffer("");
    if (!selectedProgram || !apiKey) return () => { active = false; };
    if (selectedProgram.startsWith("offering:")) {
      const owned = offerings.find(item => "offering:" + item.id === selectedProgram);
      setQuoteBusy(false);
      if (owned?.quote) setOffers([owned.quote]);
      return () => { active = false; };
    }
    setQuoteBusy(true);
    getJson(endpoint + "/offers/" + encodeURIComponent(selectedProgram), auth)
      .then((result) => {
        if (!active) return;
        if (result?.program_id !== selectedProgram || !Array.isArray(result.offers) ||
            result.offers.some((offer) => !offer.offer_id || offer.program_id!==selectedProgram ||
              !Number.isSafeInteger(offer.amount_minor) || offer.amount_minor <= 0 ||
              !["RUB","XTR"].includes(offer.currency) || !/^[a-f0-9]{64}$/.test(offer.fingerprint)) ||
            new Set(result.offers.map(offer=>JSON.stringify([offer.offer_id,offer.currency]))).size!==result.offers.length) {
          throw new Error("Каталог не подтвердил стоимость предложений");
        }
        setOffers(result.offers);
      })
      .catch((reason) => {
        if (active) setError("Не удалось получить серверные цены: " +
          (reason?.message || "ошибка каталога"));
      })
      .finally(() => { if (active) setQuoteBusy(false); });
    return () => { active = false; };
  }, [apiKey, auth, endpoint, getJson, selectedProgram, offerings]);

  const liveLead = leads.find((lead) =>
    lead.lead_id === selectedLead && lead.lifecycle_status === "active");
  const chosenQuote=offers.find(item=>quoteChoiceKey(item,offers)===selectedOffer);
  const quote=selectedProgram.startsWith("offering:")&&!offerings.some(o=>"offering:"+o.id===selectedProgram&&o.quote?.fingerprint===chosenQuote?.fingerprint)?null:chosenQuote;
  const existingOpenSale = Boolean(liveLead && quote && orders.some((order) =>
    order.lead_id === liveLead.lead_id &&
    order.customer_id === liveLead.customer_id &&
    (quote.offering_id ? order.offering_id === quote.offering_id : order.program_id === selectedProgram) && order.offer_id === quote.offer_id &&
    order.status === "active" &&
    ["not_created", "draft", "issued", "partially_paid", "paid"].includes(order.invoice_status)));
  const money = (minor, currency) => !Number.isSafeInteger(minor) ? "Сумма не подтверждена" :
    currency === "XTR" ? minor.toLocaleString("ru-RU") + " XTR" : (minor / 100).toLocaleString("ru-RU", {
      minimumFractionDigits: 2, maximumFractionDigits: 2
    }) + " " + currency;
  const selected = useMemo(
    () => orders.find((item) => item.order_id === selectedId) || null,
    [orders, selectedId]
  );
  const validConversionPlan = (transfer, row) => {
    // Older compatible servers may return only the blocked external transfer.
    // Never infer a first-party ready candidate from that legacy response.
    if (transfer.first_party_candidate === undefined) return true;
    const candidate = transfer.first_party_candidate;
    const blockers = ["interaction", "customer", "conversion", "payment", "outcome"].filter(key => !row.chain?.[key]).map(key => "missing_" + key);
    if (!row.current_payment_eligible) blockers.push("payment_not_currently_eligible");
    if (!row.verified && !blockers.length) blockers.push("outcome_not_verified");
    const hash = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
    const destination = transfer.destination, providers = destination?.provider_contracts;
    return candidate?.kind === "fulfilled_purchase_v1" && JSON.stringify(candidate.blockers) === JSON.stringify(blockers)
      && (blockers.length ? candidate.status === "blocked" && candidate.dedup_key === null && candidate.evidence_fingerprint === null
        : candidate.status === "verified_first_party" && hash(candidate.dedup_key) && hash(candidate.evidence_fingerprint))
      && transfer.consent?.purpose === "advertising_conversion_export" && transfer.consent?.status === "authority_unavailable"
      && transfer.provider_identity?.status === "unverified" && destination?.status === "transport_contract_unavailable"
      && destination.account_scope_verified === false && Array.isArray(providers) && providers.length > 0
      && new Set(providers.map(p => p?.provider)).size === providers.length
      && providers.every(p => typeof p?.provider === "string" && p.provider && typeof p.connector_status === "string" && p.connector_status && p.conversion_export_supported === false);
  };
  const exactOriginAndMoney = (row, order) => {
    const origin = row.first_party_origin, financial = row.financial_evidence, transfer = row.conversion_export;
    const verified = origin?.status === "verified_first_party";
    const capture = Boolean(row.chain?.payment);
    return order && origin?.lead_id === order.lead_id
      && ["verified_first_party", "legacy_origin_unbound", "lead_unavailable", "message_unavailable", "identity_conflict", "authority_unavailable"].includes(origin.status)
      && (verified ? typeof origin.channel === "string" && origin.channel && typeof origin.interaction_id === "string"
        && origin.interaction_id === row.chain.interaction && Number.isSafeInteger(origin.observed_at_ms) && origin.observed_at_ms >= 0
        : origin.interaction_id === null && origin.observed_at_ms === null && !row.chain?.interaction)
      && financial?.currency === order.currency
      && financial.verified_capture_minor === (capture ? order.amount_minor : null)
      && financial.current_eligible_minor === (capture && row.current_payment_eligible ? order.amount_minor : null)
      && typeof financial.readiness_reason === "string" && financial.readiness_reason
      && financial.verified_acquisition_cost_minor === null && financial.profit_minor === null
      && transfer?.status === "blocked" && transfer.sent === false
      && Array.isArray(transfer.missing) && ["verified_provider_click_identity", "conversion_export_consent", "configured_conversion_export_destination"]
        .every(reason => transfer.missing.includes(reason)) && validConversionPlan(transfer, row) && validOwnerCostStatement(row.owner_cost_statement,row,order,tenantId,businessId);
  };
  const reviewGrowth = async (orderId = null, overduePage = 0, overdueRevision = null, historyPage = 0, historyRevision = null, captureFact = null, capturePage = 0) => {
    const generation = ++reviewGeneration.current;
    const pending=pendingCost.current;
    if(pending?.auth===auth&&pending.tenantId===tenantId&&pending.businessId===businessId&&pending.orderId===orderId)
      setCostAttempt({...pending,state:"awaiting",readGeneration:null});
    setMatureConfirm("");
    setGrowthReview({ orderId, pending: true });
    const exactScope = (row) => row?.tenant_id === tenantId && row?.business_id === businessId;
    const validAmounts = (row) => row && typeof row === "object" && !Array.isArray(row) &&
      Object.values(row).every((v) => Number.isSafeInteger(v) && v >= 0);
    const validReview = (result) => {
      const groups = result.order_review_by_blocker;
      if (!groups || typeof groups !== "object" || Array.isArray(groups)) return false;
      const seen = new Set(), totals = Object.create(null);
      for (const [reason, group] of Object.entries(groups)) {
        if (!Object.hasOwn(ORDER_REVIEW_TITLE, reason) || !Array.isArray(group?.order_ids) || !group.order_ids.length ||
            !validAmounts(group.verified_minor_by_currency)) return false;
        for (const id of group.order_ids) {
          if (typeof id !== "string" || !id || seen.has(id)) return false;
          seen.add(id);
        }
        for (const [currency, minor] of Object.entries(group.verified_minor_by_currency))
          totals[currency] = (totals[currency] || 0) + minor;
      }
      const gross = result.verified_gross_captured_minor_by_currency, eligible = result.current_eligible_minor_by_currency;
      return seen.size === result.order_count - result.currently_eligible_order_count &&
        [...new Set([...Object.keys(gross), ...Object.keys(eligible), ...Object.keys(totals)])].every(currency =>
          (Object.hasOwn(gross, currency) ? gross[currency] : 0) ===
          (Object.hasOwn(eligible, currency) ? eligible[currency] : 0) + (totals[currency] || 0));
    };
    const validLossReview = result => {
      const groups = result.loss_stage_review, seen = new Set();
      if (!groups || typeof groups !== "object" || Array.isArray(groups)) return false;
      for (const [stage, rows] of Object.entries(groups)) {
        if (!["new", "contacted", "qualified", "offer_presented", "unknown"].includes(stage) || !Array.isArray(rows) || !rows.length) return false;
        for (const row of rows) {
          if (!row || typeof row.lead_id !== "string" || !row.lead_id || seen.has(row.lead_id) ||
              typeof row.channel !== "string" || !row.channel || typeof row.archived !== "boolean" ||
              (row.fact_id === null ? row.lost_at_ms !== null : typeof row.fact_id !== "string" || !row.fact_id ||
                !Number.isSafeInteger(row.lost_at_ms) || row.lost_at_ms <= 0 || row.lost_at_ms > result.observed_at_ms) ||
              (stage === "unknown" ? row.prior_stage_fact_id !== null : typeof row.prior_stage_fact_id !== "string" ||
                !row.prior_stage_fact_id || !row.fact_id || row.fact_id === row.prior_stage_fact_id)) return false;
          seen.add(row.lead_id);
        }
      }
      return validAmounts(result.stages) && seen.size === (result.stages.lost || 0);
    };
    const validLeadReview = result => {
      const rows = result.overdue_lead_review;
      const total = Object.values(result.overdue_followup_by_stage).reduce((a,b) => a+b, 0);
      const page = result.overdue_review_page;
      const validPage = page === undefined ? overduePage === 0 && overdueRevision === null
        : page?.page === overduePage && page.total === total && /^[0-9a-f]{64}$/.test(page.revision || "") &&
          (overdueRevision === null || page.revision === overdueRevision) && (overduePage === 0 || overduePage*20 < total);
      return validPage && Array.isArray(rows) && rows.length === Math.max(0,Math.min(total-overduePage*20,20)) &&
        result.overdue_lead_review_limited === (total > 20) &&
        new Set(rows.map(row => row.lead_id)).size === rows.length &&
        rows.every(row => typeof row.lead_id === "string" && row.lead_id &&
          ["new","contacted","qualified","offer_presented"].includes(row.stage) &&
          Object.hasOwn(result.overdue_followup_by_stage,row.stage) &&
          typeof row.channel === "string" && row.channel && Number.isSafeInteger(row.due_at_ms) &&
          row.due_at_ms >= 0 && row.due_at_ms <= result.observed_at_ms &&
          (row.next_contact_action == null || Object.hasOwn(NEXT_ACTION_TITLE,row.next_contact_action)) &&
          ["verified_first_party","legacy_origin_unbound","identity_conflict","lead_unavailable","message_unavailable","unavailable"].includes(row.origin_status) &&
          Array.isArray(row.product_refs_from_orders) && row.product_refs_from_orders.every(ref => ["program","offering"].includes(ref?.kind) && typeof ref.id === "string" && ref.id) &&
          row.review_only === true && row.outreach_authorized === false);
    };
    const validMatureFunnel = (row, observed) => {
      if (!row || !exactScope(row.scope) || row.scope.scope_type !== "BUSINESS" || row.scope.direction_id!==null || row.scope.offering_id!==null || !Array.isArray(row.scope.offering_ids) || row.scope.offering_ids.length || row.basis !== "canonical_mature_lead_30d" ||
          row.horizon_days !== 30 || row.observed_at_ms !== observed || row.cohort_start_ms !== observed-90*86400000 ||
          row.cohort_end_ms !== observed-30*86400000 || row.causality_proven !== false || row.outreach_authorized !== false ||
          !validAmounts(row.diagnostic_counts) || Object.keys(row.diagnostic_counts).some(k=>!Object.hasOwn(MATURE_FUNNEL_DIAGNOSTICS,k)) ||
          !Array.isArray(row.stages) || row.stages.length !== Object.keys(MATURE_FUNNEL_STAGES).length) return false;
      const stages = row.stages, keys = Object.keys(MATURE_FUNNEL_STAGES);
      if (!stages.every((v,i)=> {
        if (!v || v.stage_id !== keys[i] || v.review_only !== true || !Array.isArray(v.potential_causes) ||
            !v.potential_causes.every(k=>Object.hasOwn(MATURE_FUNNEL_REASONS,k)) ||
            !Array.isArray(v.evidence_refs) || !Array.isArray(v.review_lead_ids) || !Number.isSafeInteger(v.evidence_ref_count) ||
            v.evidence_ref_count < 0 || v.evidence_refs.length !== Math.min(v.evidence_ref_count,40) ||
            new Set(v.evidence_refs).size!==v.evidence_refs.length || !v.evidence_refs.every(x=>typeof x==="string" && /^(lead_fact|order|invoice):.+/.test(x)) ||
            !v.review_lead_ids.every(x=>typeof x==="string" && x) || new Set(v.review_lead_ids).size!==v.review_lead_ids.length) return false;
        if (i<3 || (i===6 && v.previous_stage_count===null)) return v.previous_stage_count===null && v.current_stage_count===null && v.unknown_count===null && v.observed_loss_rate===null &&
          v.evidence_ref_count===0 && v.review_lead_ids.length===0 && v.potential_causes.length===1 && v.potential_causes[0]==="exact_stage_binding_unavailable";
        const a=v.previous_stage_count,b=v.current_stage_count,u=v.unknown_count;
        return [a,b,u].every(x=>Number.isSafeInteger(x)&&x>=0) && b<=a && u<=a-b && (i===3 || a===stages[i-1].current_stage_count) &&
          v.review_lead_ids.length===Math.min(a-b,20) && (a===0 || v.evidence_ref_count>0) &&
          (a && !u ? typeof v.observed_loss_rate==="number" && v.observed_loss_rate>=0 && v.observed_loss_rate<=1 && Math.abs(v.observed_loss_rate-(a-b)/a)<=0.000050000001 : v.observed_loss_rate===null) &&
          (a===b ? v.potential_causes.length===0 : v.potential_causes.length===1 && v.potential_causes[0]!=="exact_stage_binding_unavailable");
      })) return false;
      const priority=stages.filter(s=>s.observed_loss_rate!==null && s.previous_stage_count>s.current_stage_count).sort((a,b)=>(b.previous_stage_count-b.current_stage_count)-(a.previous_stage_count-a.current_stage_count))[0]?.stage_id || null;
      return row.primary_review_stage===priority;
    };
    const validPromotionFunnel = (report, observed, leadCount) => {
      if (!exactScope(report) || report.basis!=="verified_native_first_promotion_inquiry_90d" ||
          report.causality_proven!==false || report.outreach_authorized!==false ||
          ![report.verified_first_inquiries,report.unallocated_opens,report.group_count].every(v=>Number.isSafeInteger(v)&&v>=0) ||
          report.verified_first_inquiries>leadCount || report.group_count>report.verified_first_inquiries ||
          report.limited!==(report.group_count>30) || !Array.isArray(report.rows) || report.rows.length!==Math.min(report.group_count,30)) return false;
      const keys=new Set();
      let total=0;
      for(const row of report.rows){
        if(!row || typeof row.campaign_id!=="string" || !row.campaign_id || row.campaign_id.length>128 || !["vk","max"].includes(row.channel) ||
            !Number.isSafeInteger(row.verified_first_inquiries) || row.verified_first_inquiries<=0 ||
            !validMatureFunnel(row.review,observed) || row.review.stages[3].previous_stage_count>row.verified_first_inquiries) return false;
        const key=JSON.stringify([row.campaign_id,row.channel]);
        if(keys.has(key)) return false;
        keys.add(key);total+=row.verified_first_inquiries;
      }
      return report.limited ? total<report.verified_first_inquiries : total===report.verified_first_inquiries;
    };
    const validMatureAdvisory = (a, row) => {
      const fp = row?.qualification_fingerprint, h = a?.hypothesis, hints = h?.action_hints, stage = row?.stages?.[3];
      return /^[0-9a-f]{64}$/.test(fp || "") && typeof a.actor_id === "string" && !!a.actor_id &&
        a.action_id === "mature-qualification-"+fp && Object.keys(a.goal || {}).length===2 &&
        a.goal?.mature_qualification_fingerprint===fp && JSON.stringify(a.goal.constraints)===JSON.stringify(["mature-qualification:"+fp]) &&
        typeof h?.title==="string" && typeof h.mechanism==="string" && typeof h.expected_impact==="string" && h.metric==="canonical_mature_lead_qualification_30d" && h.horizon_days===30 &&
        hints?.mature_qualification_fingerprint===fp && hints.review_key==="mature-qualification:"+fp && hints.scope==="BUSINESS" &&
        hints.advisory_only===true && hints.external_writes===false && hints.causality_proven===false && hints.budget_minor===0 && hints.minimum_sample===30 &&
        stage?.previous_stage_count>=30 && stage.previous_stage_count-stage.current_stage_count>=10 && hints.lead_count===stage.previous_stage_count && hints.qualified_count===stage.current_stage_count &&
        hints.evidence_ref_count===stage.evidence_ref_count && JSON.stringify(hints.evidence_refs)===JSON.stringify(stage.evidence_refs) &&
        JSON.stringify(hints.review_lead_ids)===JSON.stringify(stage.review_lead_ids) &&
        Array.isArray(a.saved_hypothesis_ids) && a.saved_hypothesis_ids.length<=1 && a.saved_hypothesis_ids.every(x=>typeof x==="string"&&!!x);
    };
    const validGrowthWork = (row, observed) => exactScope(row) && row.causality_proven===false && row.outreach_sent===false &&
      typeof row.limited==="boolean" && Array.isArray(row.rows) && row.rows.length<=50 &&
      (row.history_page===undefined ? historyPage===0 && historyRevision===null : row.history_page?.page===historyPage && Number.isSafeInteger(row.history_page.total) && row.history_page.total>=0 &&
        /^[0-9a-f]{64}$/.test(row.history_page.revision||"") && (historyRevision===null || row.history_page.revision===historyRevision) &&
        (historyPage===0 || historyPage*50<row.history_page.total) && row.rows.length===Math.min(row.history_page.total-historyPage*50,50) && row.limited===(row.history_page.total>50)) && new Set(row.rows.map(r=>r.work_fact_id)).size===row.rows.length &&
      (captureFact===null ? row.capture_page==null : row.capture_page?.work_fact_id===captureFact && row.capture_page.page===capturePage &&
        row.rows.some(r=>r.work_fact_id===captureFact && r.unconfirmed_capture_orders===row.capture_page.total && capturePage*20<row.capture_page.total)) &&
      row.rows.every(r=>/^[0-9a-f]{64}$/.test(r.growth_review) && [r.hypothesis_id,r.generation_event_id,r.lead_id,r.work_fact_id].every(id=>typeof id==="string"&&!!id) &&
        [r.plan_created_ms,r.work_at_ms,r.window_end_ms,r.captured_orders,r.currently_eligible_orders].every(v=>Number.isSafeInteger(v)&&v>=0) &&
        r.plan_created_ms<r.work_at_ms && r.work_at_ms<=observed && r.window_end_ms===r.work_at_ms+30*86400000 && r.currently_eligible_orders<=r.captured_orders &&
        (r.unconfirmed_capture_orders===undefined ? r.unconfirmed_capture_order_ids===undefined : Number.isSafeInteger(r.unconfirmed_capture_orders) && r.unconfirmed_capture_orders>=0 &&
          Array.isArray(r.unconfirmed_capture_order_ids) && r.unconfirmed_capture_order_ids.length===Math.min(r.unconfirmed_capture_orders-(r.work_fact_id===captureFact?capturePage*20:0),20) &&
          new Set(r.unconfirmed_capture_order_ids).size===r.unconfirmed_capture_order_ids.length && r.unconfirmed_capture_order_ids.every(id=>typeof id==="string" && id &&
            !orders.some(order=>order.order_id===id && order.lead_id!==r.lead_id))) &&
        (r.qualification_fact_id===null ? r.qualification_at_ms===null && r.captured_orders===0 && (r.unconfirmed_capture_orders??0)===0 : typeof r.qualification_fact_id==="string" && !!r.qualification_fact_id &&
          Number.isSafeInteger(r.qualification_at_ms) && r.work_at_ms<r.qualification_at_ms && r.qualification_at_ms<=Math.min(observed,r.window_end_ms)));
    const validPartnerCaptures = row => exactScope(row) && row.basis === "canonical_referral_lead_customer_pre_order_30d" &&
      row.gross_only === true && row.profit_minor === null && row.external_conversion_sent === false &&
      Number.isSafeInteger(row.strict_order_count) && validAmounts(row.unallocated_by_reason) && validAmounts(row.unallocated_gross_minor_by_currency) &&
      Array.isArray(row.rows) && row.rows.every(item => typeof item.partner_id === "string" && item.partner_id && typeof item.channel === "string" &&
        Number.isSafeInteger(item.captured_orders) && Number.isSafeInteger(item.current_eligible_orders) &&
        validAmounts(item.verified_gross_minor_by_currency) && validAmounts(item.current_eligible_minor_by_currency));
    try {
      const selectedRefs=pending?.auth===auth&&pending.tenantId===tenantId&&pending.businessId===businessId&&pending.orderId===orderId?pending.availableRefs:[];
      const selectionQuery=selectedRefs.length?"?"+new URLSearchParams(selectedRefs.map(e=>["expense_ids",e.expense_id])).toString():"";
      const cursor = new URLSearchParams();
      if(overdueRevision!==null){cursor.set("overdue_page",String(overduePage));cursor.set("overdue_revision",overdueRevision);}
      if(historyRevision!==null){cursor.set("growth_history_page",String(historyPage));cursor.set("growth_history_revision",historyRevision);}
      if(captureFact!==null){cursor.set("growth_capture_fact",captureFact);cursor.set("growth_capture_page",String(capturePage));}
      const dueQuery = cursor.size ? "?"+cursor.toString() : "";
      const result = await getJson(endpoint + (orderId ? "/orders/" + encodeURIComponent(orderId) + "/attribution"+selectionQuery : "/funnel-metrics"+dueQuery), auth);
      if (generation !== reviewGeneration.current) return;
      if (orderId) {
        const row = result?.payload;
        if (result?.kind !== "attribution_result" || !exactScope(row) || row.chain?.conversion !== orderId ||
            !Array.isArray(row.missing_chain) || !Array.isArray(row.learning_blockers) || typeof row.verified !== "boolean" ||
            typeof row.learning_eligible !== "boolean" || typeof row.current_payment_eligible !== "boolean" ||
            !exactOriginAndMoney(row, orders.find(order => order.order_id === orderId))) throw Error("Несовпадение доказательств заказа");
        setGrowthReview({ orderId, attribution: row });
        const attempt=pendingCost.current;
        if(attempt?.auth===auth&&attempt.tenantId===tenantId&&attempt.businessId===businessId&&attempt.orderId===orderId){
          const state=classifyCostAttempt(attempt,row);
          if(state==="confirmed"){setCostAttempt(null);setNotice("Расходы сохранены и подтверждены сервером.");}
          else setCostAttempt({...attempt,state,readGeneration:generation});
        }
        return row;
      } else {
        if (!exactScope(result) || !Number.isSafeInteger(result.lead_count) || !Number.isSafeInteger(result.order_count) ||
            !Number.isSafeInteger(result.externally_verified_order_count) || !Number.isSafeInteger(result.currently_eligible_order_count) ||
            !validAmounts(result.verified_gross_captured_minor_by_currency) || !validAmounts(result.current_eligible_minor_by_currency) ||
            !Number.isSafeInteger(result.legacy_payment_provenance_unknown_order_count) || !validAmounts(result.legacy_payment_provenance_unknown_minor_by_currency) || !validAmounts(result.current_legacy_eligible_minor_by_currency) ||
            !validAmounts(result.overdue_followup_by_stage) || !Array.isArray(result.priority_review_stages) || !validReview(result) || !validLeadReview(result) || !validLossReview(result) ||
            (result.verified_partner_referral_captures != null && !validPartnerCaptures(result.verified_partner_referral_captures)) ||
            (result.mature_funnel_loss != null && !validMatureFunnel(result.mature_funnel_loss,result.observed_at_ms)) ||
            (result.verified_promotion_funnel != null && !validPromotionFunnel(result.verified_promotion_funnel,result.observed_at_ms,result.lead_count)) ||
            (result.mature_qualification_advisory != null && !validMatureAdvisory(result.mature_qualification_advisory,result.mature_funnel_loss)) ||
            (captureFact!==null && result.mature_growth_work==null) ||
            (result.mature_growth_work != null && !validGrowthWork(result.mature_growth_work,result.observed_at_ms)) ||
            (result.mature_growth_work?.review_completion != null && !readGrowthCompletion(result.mature_qualification_advisory,result.mature_growth_work)) ||
            result.net_revenue_not_computed !== true || !qualificationValid(result.buyer_qualification) || !calibrationValid(result.buyer_qualification,result.observed_at_ms) ||
            !qualificationProposalsValid(result.buyer_qualification, result.tenant_id, result.business_id)) throw Error("Сервер не подтвердил показатели");
        setGrowthReview({ orderId, metrics: result });
        return result;
      }
    } catch (reason) {
      if (generation === reviewGeneration.current) setGrowthReview({ orderId, error: (historyRevision!==null ? "Страница истории не подтверждена. Обновите показатели: " : overdueRevision === null ? "Данные не подтверждены: " : "Страница очереди не подтверждена. Обновите показатели: ") + (reason?.message || "ошибка сервера") });
    }
  };
  const saveMature = async (a) => {
    if (busy || matureConfirm!==a.action_id || a.saved_hypothesis_ids.length) return;
    setBusy(true); setMatureConfirm(""); setNotice("Сохраняем только гипотезу, без запуска эксперимента…");
    try {
      try {
        await postJson(apiBase.replace(/\/$/, "") + "/actions/execute", {action_type:"growth_strategy_generate@v1",
          payload:{tenant_id:tenantId,business_id:businessId,user_id:a.actor_id,channel:"web",goal:a.goal}},
          {...auth,"X-Action-ID":a.action_id,"X-Idempotency-Key":a.action_id});
      } catch (_) { /* A missing acknowledgment is not permission to repeat a command. */ }
      const current = (await reviewGrowth())?.mature_qualification_advisory;
      setNotice(current?.action_id===a.action_id && current.saved_hypothesis_ids.length===1 ?
        "Гипотеза сохранена и подтверждена сервером. Эксперимент не запущен." : "Сохранение не подтверждено или выборка изменилась. Сначала обновите показатели.");
    } finally {setBusy(false);}
  };
  const dispatchCostAttempt=async(attempt)=>{
    if(costOperation.current||pendingCost.current?.key!==attempt.key)return;
    const token={},generation=reviewGeneration.current;
    costOperation.current=token;setCostBusy(true);
    setCostAttempt({...attempt,state:"awaiting",readGeneration:null});
    setNotice("Сохраняем только классификацию расходов…");
    try{
      try{await postJson(apiBase.replace(/\/$/,"")+"/actions/execute",JSON.parse(attempt.body),{...auth,"X-Action-ID":attempt.key,"X-Idempotency-Key":attempt.key});}catch(_){}
      if(costOperation.current!==token)return;
      setNotice("");
      if(generation!==reviewGeneration.current)return;
      await reviewGrowth(attempt.orderId);
    }finally{
      if(costOperation.current===token){costOperation.current=null;setCostBusy(false);}
    }
  };
  const readCostPage=async(order,statement,kind,page)=>{
    const row=growthReview?.orderId===order.order_id&&growthReview.attribution,generation=reviewGeneration.current;
    if(busy||row?.owner_cost_statement!==statement)throw Error("Сначала обновите карточку заказа");
    const result=await getJson(endpoint+"/orders/"+encodeURIComponent(order.order_id)+"/attribution?"+new URLSearchParams({expense_kind:kind,expense_page:String(page)}),auth);
    const data=result?.payload, next=data?.owner_cost_statement;
    if(generation!==reviewGeneration.current||result?.kind!=="attribution_result"||data?.tenant_id!==tenantId||data?.business_id!==businessId||data?.chain?.conversion!==order.order_id||
       data?.verified!==row.verified||data?.current_payment_eligible!==row.current_payment_eligible||!validOwnerCostStatement(next,data,order,tenantId,businessId)||
       next?.anchor!==statement.anchor||next?.statement_id!==statement.statement_id||next?.statement_decision_id!==statement.statement_decision_id||next?.current!==statement.current||
       next?.action?.actor_id!==statement.action.actor_id||next?.expense_catalog?.kind!==kind||next.expense_catalog.page!==page)throw Error("Доказательства заказа или страница изменились");
    return next;
  };
  const saveOrderCosts=async(order,statement,request,selectedRefs)=>{
    const row=growthReview?.orderId===order.order_id&&growthReview.attribution;
    if(busy||pendingCost.current||!statement.anchor||request.anchor!==statement.anchor||
      request.expected_statement_id!==statement.statement_id||row?.owner_cost_statement!==statement)return;
    const key="order-cost-"+crypto.randomUUID();
    const attempt={auth,tenantId,businessId,orderId:order.order_id,key,actor:statement.action.actor_id,
      anchor:statement.anchor,expectedStatementId:statement.statement_id,initialCurrent:statement.current,verified:row.verified,eligible:row.current_payment_eligible,
      availableRefs:selectedRefs.filter(e=>Object.values(request.costs).some(entries=>entries?.some(x=>x.expense_id===e.expense_id))),
      body:JSON.stringify({action_type:"business_admin@v1",payload:{tenant_id:tenantId,business_id:businessId,user_id:statement.action.actor_id,channel:"web",op:"order_cost_statement",arg:JSON.stringify(request)}}),
      state:"awaiting",readGeneration:null};
    setCostAttempt(attempt);await dispatchCostAttempt(attempt);
  };
  const costReadCurrent=!!costAttempt&&costAttempt.readGeneration===reviewGeneration.current&&growthReview?.orderId===costAttempt.orderId&&!!growthReview.attribution;
  const retryCost=()=>{
    if(!busy&&costReadCurrent&&costAttempt.state==="retry"&&pendingCost.current===costAttempt)
      void dispatchCostAttempt(costAttempt);
  };
  const closeCost=()=>{
    if(!busy&&costReadCurrent&&costAttempt.state==="conflict"&&pendingCost.current===costAttempt){
      setCostAttempt(null);setNotice("Предыдущий запрос закрыт без повторной записи. Используйте актуальные доказательства.");
    }
  };
  const displayAmounts = (values) => Object.entries(values).map(([currency, minor]) => money(minor, currency)).join("; ") || "нет подтверждённых сумм";
  const paymentText = (o) => {
    if (o.payment_readiness_reason === "commercial_yookassa_live_merchant_required") return "Боевой кабинет не подтверждён; оплата не допущена к исполнению";
    if (o.provider_verified === true && o.strict_capture_verified === false) return "Историческая оплата; требуется сверка боевого режима PSP";
    if (o.payment_readiness_reason === "payment_reversed_or_disputed") return "Актуальность оплаты не подтверждена (возврат, спор или проверка)";
    if (o.invoice_status === "credited") return o.provider_verified === true
      ? "Счёт кредитован; историческая оплата подтверждена. Сумма возврата не установлена."
      : "Счёт кредитован; подтверждения оплаты нет.";
    if (o.invoice_status === "paid") {
      if (o.current_payment_eligible === true) return "Оплата подтверждена, возврат не обнаружен";
      if (o.provider_verified === true) return "Платёж подтверждён PSP; актуальная готовность не подтверждена";
      return "Оплачен в Billing (PSP ещё не сверена)";
    }
    if (o.invoice_status === "partially_paid") return "Частично оплачен";
    if (o.invoice_status === "issued") return "Счёт выставлен, оплата не подтверждена";
    if (["not_created","draft"].includes(o.invoice_status)) return "Исходный счёт не завершён";
    return "Статус счёта: " + (o.invoice_status || "неизвестен");
  };

  const showLeadContext = async (leadId, hypothesis = null, force = false) => {
    if (!loaded || busy) return;
    const generation = ++contextGeneration.current;
    setGrowthSelection(hypothesis ? {leadId,fingerprint:hypothesis} : null);
    if (leadId === focusedLead && !hypothesis && !force) {
      setFocusedLead("");
      setLeadContext(null);
      setLeadContextError("");
      return;
    }
    setFocusedLead(leadId);
    setLeadContext(null);
    setLeadContextError("");
    try {
      const url = endpoint + "/leads/" + encodeURIComponent(leadId);
      const [data, advisory] = await Promise.all([getJson(url + "/context", auth), getJson(url + "/funnel-advisory", auth)]);
      if (generation !== contextGeneration.current) return;
      const scoped = row => row?.tenant_id === tenantId && row?.business_id === businessId && row?.lead_id === leadId;
      if (!scoped(data) || !scoped(advisory) || !data.context_fingerprint || advisory.context_fingerprint !== data.context_fingerprint ||
          !Array.isArray(data.orders) || !Number.isSafeInteger(data.inbound_message_count) || advisory.advisory_only !== true ||
          !["discovered", "engaged", "need_known", "qualified", "offer_presented", "checkout", "won", "lost"].includes(advisory.derived_stage)) {
        throw new Error("Сервер не подтвердил единый актуальный контекст обращения. Повторите проверку");
      }
      setLeadContext({...data, advisory});
    } catch (reason) {
      if (generation === contextGeneration.current) setLeadContextError("Контекст недоступен: " + (reason?.message || "ошибка сервера"));
    }
  };

  const createOrder = async (event) => {
    event.preventDefault();
    if (!loaded || busy || offeringReadLock.current || !apiKey || !liveLead || !quote ||
        !selectedProgram || existingOpenSale) return;
    const combination = JSON.stringify([tenantId, businessId, liveLead.lead_id,
      liveLead.customer_id, selectedProgram, quote.offer_id,quote.currency,quote.fingerprint]);
    if (pendingRequest.current?.combination !== combination) {
      pendingRequest.current = { combination, key: crypto.randomUUID() };
    }
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const response = await postJson(endpoint + "/orders", {
        lead_id: liveLead.lead_id, customer_id: liveLead.customer_id,
        ...(quote.offering_id ? {offering_id: quote.offering_id, offer_fingerprint: quote.fingerprint} : {program_id: selectedProgram, offer_id: quote.offer_id, currency: quote.currency, offer_fingerprint: quote.fingerprint}),
        idempotency_key: pendingRequest.current.key,
      }, auth);
      if (!receiptIsOrder(response) || response.amount_minor !== quote.amount_minor ||
          response.currency !== quote.currency || response.offer_fingerprint!==quote.fingerprint || (quote.offering_id ? response.offering_id !== quote.offering_id || response.offer_fingerprint !== quote.fingerprint || response.program_id !== null || response.paid_minor !== 0 : response.program_id !== selectedProgram) ||
          response.lead_id !== liveLead.lead_id ||
          response.customer_id !== liveLead.customer_id ||
          response.offer_id !== quote.offer_id) {
        throw new Error("Создание счёта не совпало с подтверждённым предложением");
      }
      const persisted = await getJson(endpoint + "/orders/" +
        encodeURIComponent(response.order_id), auth);
      if (!receiptIsOrder(persisted) || persisted.invoice_id !== response.invoice_id ||
          persisted.amount_minor !== response.amount_minor ||
          persisted.currency !== response.currency || persisted.offer_fingerprint!==quote.fingerprint || persisted.lead_id!==liveLead.lead_id || persisted.customer_id!==liveLead.customer_id || persisted.offer_id!==quote.offer_id || (!quote.offering_id && persisted.program_id!==selectedProgram) || (quote.offering_id && (persisted.offering_id !== quote.offering_id || persisted.offer_fingerprint !== quote.fingerprint || persisted.program_id !== null || persisted.checkout_supported !== false || persisted.fulfilment_supported !== false))) {
        throw new Error("Запись счёта не подтверждена повторным чтением");
      }
      pendingRequest.current = null;
      setSelectedId(persisted.order_id);
      setNotice("Заказ и счёт сохранены в " + PUBLIC_BRAND + ". Оплата ещё не подтверждена.");
      await refresh();
    } catch (reason) {
      setError("Создание счёта не завершено: " + (reason?.message || "ошибка сети") +
        ". Обновите список; повторная отправка использует прежний ключ операции.");
    } finally {
      setBusy(false);
    }
  };

  const recoverOrderInvoice = async (order) => {
    if (busy || !receiptIsOrder(order) || order.status !== "active" || !["not_created","draft"].includes(order.invoice_status)) return;
    if (!window.confirm("Восстановить исходный счёт по сохранённой цене? Новый заказ не создаётся, оплата не проводится.")) return;
    const generation = refreshGeneration.current;
    const url = endpoint + "/orders/" + encodeURIComponent(order.order_id);
    setBusy(true); setError(""); setNotice("");
    try {
      try { await postJson(url + "/recover-invoice", {}, auth); } catch { /* Read back the exact durable order; never repeat an unknown write. */ }
      if (generation !== refreshGeneration.current) return;
      const saved = await getJson(url, auth);
      if (generation !== refreshGeneration.current) return;
      if (!receiptIsOrder(saved) || saved.order_id!==order.order_id || saved.invoice_id!==order.invoice_id ||
          saved.offering_id!==order.offering_id || saved.program_id!==order.program_id || saved.offer_id!==order.offer_id || saved.offer_fingerprint!==order.offer_fingerprint || saved.lead_id!==order.lead_id || saved.customer_id!==order.customer_id ||
          saved.amount_minor!==order.amount_minor || saved.currency!==order.currency || saved.invoice_status!=="issued" || saved.paid_minor!==0 ||
          saved.provider_verified!==false || saved.current_payment_eligible!==false || (order.offering_id && (saved.checkout_supported!==false || saved.fulfilment_supported!==false)))
        throw new Error("Сохранение исходного счёта не подтверждено");
      await refresh();
      if (refreshGeneration.current===generation+1) {setReconciliation(null); setNotice("Исходный счёт восстановлен. Оплата не подтверждена.");}
    } catch (reason) {
      if (generation===refreshGeneration.current) setError("Восстановление не подтверждено: " + (reason?.message || "ошибка сети") + ". Обновите список перед повтором.");
    } finally { if (generation===refreshGeneration.current) setBusy(false); }
  };

  const startCheckout = async (order) => {
    if (!apiKey || busy || !receiptIsOrder(order) || order.checkout_supported === false || order.status !== "active" ||
        order.invoice_status !== "issued" || order.paid_minor !== 0) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const session = await postJson(endpoint + "/orders/" +
        encodeURIComponent(order.order_id) + "/checkout", {}, auth);
      if (session?.order_id !== order.order_id || session?.invoice_id !== order.invoice_id ||
          session?.tenant_id !== tenantId || session?.business_id !== businessId ||
          session?.amount_minor !== order.amount_minor || session?.currency !== order.currency ||
          session?.status !== "awaiting_payment" || !session?.external_reference ||
          !isSafeCheckoutUrl(session.checkout_url)) {
        throw new Error("PSP не подтвердил безопасную ссылку и привязку платежа");
      }
      setCheckoutLinks((old) => ({ ...old, [order.order_id]: session.checkout_url }));
      setNotice("Ссылка получена от PSP. Переход к оплате не означает поступление денег.");
    } catch (reason) {
      setError("Checkout недоступен или не подтверждён: " + (reason?.message || "ошибка сервера") +
        ". Никакой платёж не отмечен полученным.");
    } finally {
      setBusy(false);
    }
  };

  const enrollBuyer = async (order, readOnly=false) => {
    if (busy || enrollmentLock.current || !apiKey || !receiptIsOrder(order) || !order.program_id ||
        (!readOnly && (!order.current_payment_eligible || !order.provider_verified || order.status !== "active"))) return;
    const generation = refreshGeneration.current, operation = {};
    enrollmentLock.current = operation;
    const current = () => generation === refreshGeneration.current && enrollmentLock.current === operation;
    const programUrl = apiBase.replace(/\/$/, "") + "/business-workspace/programs/" + encodeURIComponent(order.program_id);
    const url = programUrl + "/enrollments";
    const old = enrollmentChecks[order.order_id];
    let receiptId = old?.receiptId || null, attempted = !!old;
    const mark = value => { if(current()) setEnrollmentChecks(previous => ({...previous,[order.order_id]:value})); };
    setBusy(true);setNotice("");setError("");
    try {
      const program = await getJson(programUrl, auth);
      if(!current())return;
      if(program?.tenant_id!==tenantId || program.business_id!==businessId || program.id!==order.program_id ||
          program.access_mode!=="paid" || !Array.isArray(program.lessons) || !program.lessons.length) throw Error("program_scope_unconfirmed");
      const read = async () => {
        const rows=(await getJson(url,auth))?.enrollments;
        if(!current())return null;
        if(!validProgramEnrollmentList(rows,program))throw Error("enrollment_readback_invalid");
        const row=rows.find(item=>item.customer_id===order.customer_id);
        if(row && row.commercial_order_id!==order.order_id || receiptId && row?.id!==receiptId) throw Error("enrollment_binding_unconfirmed");
        return row || null;
      };
      // Read before sending: after a reload or lost response, an existing
      // receipt ends the operation without a second enrollment command.
      let saved=await read();
      if(!current())return;
      if(!saved && !readOnly && !attempted) {
        attempted=true;
        try {
          const receipt=await postJson(url,{customer_id:order.customer_id,order_id:order.order_id},auth);
          if(validProgramEnrollment(receipt,program,order.customer_id) && receipt.commercial_order_id===order.order_id) receiptId=receipt.id;
        }catch{/* The command may have committed; canonical readback below. */}
        if(!current())return;
        saved=await read();
      }
      if(!current())return;
      if(saved){
        mark({receiptId:saved.id,confirmed:true});
        // This is historical enrollment evidence, not proof of delivery or
        // access now. Payment reversal remains the canonical paid-access owner's decision.
        setNotice("Зачисление подтверждено по исходному заказу. Доставка уроков не подтверждена; доступ зависит от актуальной оплаты.");
      }else{
        mark(null);
        setNotice("Подтверждённого зачисления пока нет. Повторная команда не отправлялась.");
      }
    } catch {
      if(current()){
        if(attempted) mark({receiptId,confirmed:false});
        setError("Зачисление не удалось сверить. Сначала проверьте серверную запись без повторной команды.");
      }
    } finally { if(current()) { enrollmentLock.current=null;setBusy(false); } }
  };

  const reconcilePayment = async (order) => {
    if (!apiKey || busy || !receiptIsOrder(order) ||
        (!checkoutLinks[order.order_id] && order.provider_verified !== true)) return;
    ++reviewGeneration.current; setGrowthReview(null);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      // Owner sends *no* claimed payment amount, merchant, token, or status.
      // Only server-trusted PSP evidence may change canonical Billing.
      const result = await postJson(endpoint + "/orders/" +
        encodeURIComponent(order.order_id) + "/reconcile", {}, auth);
      if (result?.order_id !== order.order_id || result?.invoice_id !== order.invoice_id ||
          typeof result.provider_verified !== "boolean" ||
          !Number.isSafeInteger(result.paid_minor) ||
          !Number.isSafeInteger(result.total_minor) ||
          result.total_minor !== order.amount_minor ||
          result.paid_minor < 0 || result.paid_minor > result.total_minor) {
        throw new Error("PSP не вернул привязанное к счёту подтверждение");
      }
      const persisted = await getJson(endpoint + "/orders/" +
        encodeURIComponent(order.order_id), auth);
      if (!receiptIsOrder(persisted) || persisted.invoice_id !== order.invoice_id ||
          persisted.amount_minor !== order.amount_minor ||
          persisted.currency !== order.currency) {
        throw new Error("Не подтверждено сохранение итогового состояния Billing");
      }
      if (result.provider_verified === true &&
          (persisted.provider_verified !== true ||
            persisted.invoice_status !== result.billing_status ||
            !["paid", "credited"].includes(persisted.invoice_status) ||
            persisted.paid_minor !== persisted.amount_minor)) {
        throw new Error("Статус PSP не совпадает с каноническим счётом");
      }
      await refresh();
      const observedAt = Date.parse(result.refund_observed_at || "");
      const verifiedLifetimeNet = result.provider_verified === true &&
        result.refund_observation_status === "complete_payment_lifetime" && Number.isFinite(observedAt) &&
        Number.isSafeInteger(result.verified_refunded_minor) && result.verified_refunded_minor >= 0 &&
        result.verified_refunded_minor <= result.total_minor && result.verified_net_minor === result.total_minor - result.verified_refunded_minor &&
        Array.isArray(result.refund_evidence_ids) && Boolean(result.verified_refunded_minor) === Boolean(result.refund_evidence_ids.length);
      const refundReason = {
        refund_history_incomplete: "не все возвраты связаны с подтверждёнными записями",
        refund_pending: "есть незавершённый возврат",
        refund_record_provider_mismatch: "в записи и PSP разные сведения",
        refund_records_invalid: "записи возвратов противоречат друг другу",
        refund_provider_read_unavailable: "не удалось прочитать возвраты у PSP",
        refund_aggregate_or_records_unavailable: "нет полной суммы или источника записей",
        live_merchant_payment_not_proven: "не подтверждён боевой кабинет",
        refund_authority_unconfigured: "сверка возвратов не подключена"
      }[result.refund_observation_status];
      const refundNote = verifiedLifetimeNet
        ? `Подтверждённые возвраты по этому платежу: ${money(result.verified_refunded_minor, order.currency)}. Получено за вычетом этих возвратов: ${money(result.verified_net_minor, order.currency)}. Без учёта комиссий и иных расходов. Сверено ${new Date(observedAt).toLocaleString("ru-RU")}.`
        : "Размер возврата и чистая выручка не подтверждены" + (refundReason ? " (" + refundReason + ")" : "");
      setNotice(result.provider_status === "refunded"
        ? `PSP подтвердил возврат. ${refundNote}; историческая оплата не является новой продажей.`
        : result.provider_verified === true && persisted.current_payment_eligible === true
          ? "PSP-платёж подтверждён и отражён в Billing. Доставка ещё не доказана." + (verifiedLifetimeNet ? " " + refundNote : "")
          : result.provider_verified === true
            ? "Историческая оплата подтверждена; актуальная готовность заказа не подтверждена."
            : "PSP не подтвердил окончательную оплату. Проверьте текущее состояние счёта.");
    } catch (reason) {
      setError("Сверка оплаты не завершена: " + (reason?.message || "ошибка сервера") +
        ". Состояние оплаты определяет только сервер.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel" aria-labelledby="commercial-orders-heading">
      <div className="panel-title-row">
        <div>
          <p className="eyebrow">Канонический коммерческий маршрут</p>
          <h2 id="commercial-orders-heading">Заказы и платежи</h2>
        </div>
        <button type="button" className="ghost" disabled={busy || !apiKey}
          onClick={() => void refresh()}>
          {busy ? "Обновляем…" : "Обновить"}
        </button>
      </div>
      <p className="muted-text">Клиент и программа берутся только из канонических владельцев.
        Цена поступает из серверного каталога. Создание счёта и переход к PSP не являются
        подтверждением платежа, прав на обучение или доставки.</p>
      {error ? <div className="error-box inline-error" role="alert">{error}</div> : null}
      {notice ? <p role="status">{notice}</p> : null}
      {!loaded && !error ? <p className="muted-text">Подтверждённые данные загружаются.</p> : null}
      {loaded?<PartnerOpportunityWorkspace key={tenantId+":"+businessId} tenantId={tenantId} businessId={businessId} endpoint={endpoint} auth={auth} postJson={postJson}
        knownPartnerIds={[...new Set((growthReview?.metrics?.verified_partner_referral_captures?.rows||[]).map(row=>row.partner_id))]}/>:null}
      {loaded ? <div className="recovery-box" aria-label="Подтверждённые коммерческие показатели">
        <h3>Коммерческие показатели по каноническим заказам</h3>
        <button type="button" className="ghost" disabled={busy || growthReview?.pending} onClick={() => void reviewGrowth()}>Проверить показатели</button>
        {growthReview?.orderId === null && growthReview.error ? <p role="alert">{growthReview.error}</p> : null}
        {growthReview?.metrics ? <>
          <p>Связанных обращений: {growthReview.metrics.lead_count}. Заказов: {growthReview.metrics.order_count}.</p>
          <p>Исторически подтверждённых оплат: {growthReview.metrics.externally_verified_order_count}; {displayAmounts(growthReview.metrics.verified_gross_captured_minor_by_currency)}.</p>
          <p>Заказов с актуальной подтверждённой готовностью: {growthReview.metrics.currently_eligible_order_count}; строго подтверждённые суммы: {displayAmounts(growthReview.metrics.current_eligible_minor_by_currency)}.</p>
          {Object.keys(growthReview.metrics.current_legacy_eligible_minor_by_currency||{}).length ? <p>Исторические оплаты с актуальной готовностью, но без подтверждения режима: {displayAmounts(growthReview.metrics.current_legacy_eligible_minor_by_currency)}.</p> : null}
          <p>Приоритет проверки просроченных контактов: {growthReview.metrics.priority_review_stages.map(stage =>
            (STAGE_TITLE[stage] || stage) + " — " + growthReview.metrics.overdue_followup_by_stage[stage]).join("; ") || "нет просроченных назначений"}.</p>
          <small>Это очередь проверки, не доказанная причина потери. Чистая выручка, маржа и прибыль не рассчитаны.</small>
          {growthReview.metrics.verified_partner_referral_captures && <section aria-label="Подтверждённые оплаты по партнёрским рекомендациям">
            <h4>Подтверждённые оплаты по партнёрским рекомендациям</h4>
            <small>Точная связь с обращением до заказа в течение 30 дней. Валовые оплаты, не доказанная причинность, чистая выручка или прибыль. Конверсии наружу не отправлялись.</small>
            {growthReview.metrics.verified_partner_referral_captures.rows.map(row => <article key={row.partner_id + ":" + row.channel} className="timeline-row">
              <strong>Партнёр {row.partner_id} · {row.channel}</strong>
              <span>{row.captured_orders} оплат: {displayAmounts(row.verified_gross_minor_by_currency)}</span>
              <span>Актуальная готовность: {row.current_eligible_orders}; {displayAmounts(row.current_eligible_minor_by_currency)}</span>
            </article>)}
            <p>Не распределено: {displayAmounts(growthReview.metrics.verified_partner_referral_captures.unallocated_gross_minor_by_currency)}; заказов: {Object.values(growthReview.metrics.verified_partner_referral_captures.unallocated_by_reason).reduce((a,b)=>a+b,0)}.</p>
          </section>}
          <div aria-label="Очередь проверки обращений">
            <h4>Просроченные действия владельца</h4>
            <small>Приоритет по наблюдаемому числу просрочек этапа, затем сроку. Это не прогноз покупки, не доказанная причина потери и не разрешение на сообщение.</small>
            {growthReview.metrics.overdue_review_page ? (() => {
              const {page,total,revision}=growthReview.metrics.overdue_review_page;
              return <><p>Страница {page+1} из {Math.max(1,Math.ceil(total/20))}; всего просрочено {total}.</p>
                <div role="group" aria-label="Страницы просроченных обращений">
                  <button type="button" className="ghost" disabled={busy || page===0} onClick={()=>void reviewGrowth(null,page-1,revision)}>Назад</button>
                  <button type="button" className="ghost" disabled={busy || (page+1)*20>=total} onClick={()=>void reviewGrowth(null,page+1,revision)}>Далее</button>
                </div></>;
            })() : growthReview.metrics.overdue_lead_review_limited && <p>Показаны первые 20 обращений. Для продолжения обновите версию сервера.</p>}
            {growthReview.metrics.overdue_lead_review.map(row => <article key={row.lead_id} className="timeline-row">
              <strong>{STAGE_TITLE[row.stage]} · {row.channel}</strong>
              <span>Следующее действие: {NEXT_ACTION_TITLE[row.next_contact_action] || "не указано"}; срок {leadLocalStart(row.due_at_ms, leadWork?.business_timezone).replace("T"," ") || "сверьте карточку"}.</span>
              <span>{row.origin_status === "verified_first_party" ? "Исходное обращение подтверждено" : "Исходное обращение не подтверждено"}; {row.product_refs_from_orders.length ? "Есть связанный заказ" : "Товар или услуга не установлены"}.</span>
              <button type="button" className="ghost" disabled={!leads.some(lead=>lead.lead_id===row.lead_id)}
                onClick={() => { if (focusedLead!==row.lead_id) void showLeadContext(row.lead_id); }}>Открыть обращение № {row.lead_id.slice(-8)}</button>
            </article>)}
          </div>
          {growthReview.metrics.verified_promotion_funnel && (() => {
            const report=growthReview.metrics.verified_promotion_funnel;
            return <section aria-label="Первые обращения по промоссылкам">
              <h4>Первые обращения по промоссылкам</h4>
              <p>Подтверждённые первые обращения VK/MAX за 90 дней: {report.verified_first_inquiries}. Открытия зарегистрированных ссылок без подтверждённой связи с первым обращением: {report.unallocated_opens}.</p>
              <small>Это последующие результаты CRM-групп по всему бизнесу, включая другие продукты, а не рекламные показы, клики, причина продажи или атрибуция выручки кампании. Переходы считаются для зрелых обращений за первые 30 дней. Повтор — новая подтверждённая оплата по тому же обращению после первой подтверждённой оплаты в этом окне. Рассылка не разрешена.</small>
              {report.limited && <p>Показаны 30 крупнейших групп из {report.group_count}.</p>}
              {report.rows.map(group=><article key={JSON.stringify([group.campaign_id,group.channel])} className="timeline-row">
                <strong>Кампания {group.campaign_id} · {group.channel}</strong>
                <span>Подтверждено первых обращений: {group.verified_first_inquiries}.</span>
                {group.review.primary_review_stage && <p>Приоритет разбора: {MATURE_FUNNEL_STAGES[group.review.primary_review_stage]}.</p>}
                {group.review.stages.filter(row=>row.previous_stage_count!==null).map(row=><details key={row.stage_id}>
                  <summary>{MATURE_FUNNEL_STAGES[row.stage_id]}: {row.current_stage_count} из {row.previous_stage_count}</summary>
                  {row.unknown_count>0 && <p>Результат не подтверждён: {row.unknown_count}; доля не рассчитана.</p>}
                  {row.review_lead_ids.map(id=><button type="button" className="ghost" key={id} disabled={!leads.some(lead=>lead.lead_id===id)}
                    onClick={()=>{if(focusedLead!==id) void showLeadContext(id);}}>Разобрать обращение № {id.slice(-8)}</button>)}
                  {row.previous_stage_count-row.current_stage_count>row.review_lead_ids.length && <small>Показаны первые 20 обращений.</small>}
                </details>)}
              </article>)}
            </section>;
          })()}
          {growthReview.metrics.mature_funnel_loss && <section aria-label="Диагностика переходов зрелых обращений">
            <h4>Диагностика переходов зрелых обращений</h4>
            <small>Только обращения, созданные 30–90 дней назад. Для каждого проверяем подтверждённые переходы за первые 30 дней; это не количество потерянных клиентов, не доказанная причина отказа и не разрешение на рассылку. Повтор: новая подтверждённая оплата по тому же обращению, заказ создан строго после первой подтверждённой оплаты, внутри исходного 30-дневного окна. Повторные заказы не удваивают обращения; это не метрика удержания всех клиентов.</small>
            {growthReview.metrics.mature_funnel_loss.primary_review_stage && <p>Приоритет разбора по числу неподтверждённых переходов: {MATURE_FUNNEL_STAGES[growthReview.metrics.mature_funnel_loss.primary_review_stage]}.</p>}
            {Object.entries(growthReview.metrics.mature_funnel_loss.diagnostic_counts).map(([k,v])=><p key={k}>{MATURE_FUNNEL_DIAGNOSTICS[k]}: {v}.</p>)}
            {growthReview.metrics.mature_funnel_loss.stages.map(row=><details key={row.stage_id}>
              <summary>{MATURE_FUNNEL_STAGES[row.stage_id]}: {row.previous_stage_count===null ? "не измерено" : row.current_stage_count+" из "+row.previous_stage_count}</summary>
              {row.previous_stage_count===null ? <p>Нет точной связи событий, переход не рассчитан.</p> : <>
                <p>{row.observed_loss_rate===null ? (row.unknown_count ? "Часть результатов недоступна: "+row.unknown_count+"; доля не рассчитана." : "Нет наблюдений для расчёта доли.") : "Доля без подтверждённого перехода: "+(row.observed_loss_rate*100).toLocaleString("ru-RU",{maximumFractionDigits:2})+"%."}</p>
                {row.potential_causes.map(reason=><p key={reason}>{MATURE_FUNNEL_REASONS[reason]} — требует проверки владельца.</p>)}
                <p>Ссылок на факты, заказы и счета: {row.evidence_ref_count}; показано {row.evidence_refs.length}.</p>
                {row.evidence_refs.length>0 && <details><summary>Посмотреть идентификаторы доказательств</summary><ul>{row.evidence_refs.map(ref=><li key={ref}><small>{ref}</small></li>)}</ul></details>}
                {row.review_lead_ids.map(id=><button type="button" className="ghost" key={id} disabled={!leads.some(lead=>lead.lead_id===id)} onClick={()=>{if(focusedLead!==id) void showLeadContext(id);}}>Разобрать обращение № {id.slice(-8)}</button>)}
                {row.previous_stage_count-row.current_stage_count>row.review_lead_ids.length && <small>Показаны первые 20 обращений.</small>}
              </>}
            </details>)}
            {growthReview.metrics.mature_qualification_advisory && (()=>{
              const a=growthReview.metrics.mature_qualification_advisory;
              const completion=readGrowthCompletion(a,growthReview.metrics.mature_growth_work);
              return <article aria-label="Гипотеза квалификации по зрелым обращениям"><h4>{a.hypothesis.title}</h4>
                <p>{a.hypothesis.mechanism}</p><p>{a.hypothesis.expected_impact}</p>
                <small>Только гипотеза в существующем плане роста. Бюджет 0, рассылка и эксперимент не запущены.</small>
                {a.saved_hypothesis_ids.length ? <><p>Сохранено в плане роста.</p>
                  {!completion&&<p role="status">Полное подтверждение ранее записанных действий недоступно. Обновите показатели перед новым разбором.</p>}
                  {completion?.completed.length>0&&<p>По этой гипотезе уже подтверждено действий: {completion.completed.length}.</p>}
                  {completion?.blocked.length>0&&<p>Ранее записано без текущего подтверждения: {completion.blocked.length}. Повторный разбор не предлагается.</p>}
                  {completion?.available.map(id=>
                    <button type="button" className="ghost" key={id} disabled={!leads.some(l=>l.lead_id===id && l.lifecycle_status==="active" && ["new","contacted"].includes(l.sales_stage))} onClick={()=>void showLeadContext(id,a.goal.mature_qualification_fingerprint)}>Разобрать по гипотезе № {id.slice(-8)}</button>)}</> : matureConfirm===a.action_id ?
                  <button type="button" disabled={busy} onClick={()=>void saveMature(a)}>Подтвердить сохранение гипотезы</button> :
                  <button type="button" disabled={busy} onClick={()=>setMatureConfirm(a.action_id)}>Подготовить сохранение гипотезы</button>}
              </article>;
            })()}
          </section>}
          {growthReview.metrics.mature_growth_work && <section aria-label="История действий по гипотезам роста">
            <h4>История действий по гипотезам роста</h4>
            <small>Запланированные владельцем уточнения потребности и последующие подтверждённые факты в течение 30 дней. Это не доказанная причина продажи, не эксперимент и не рассылка.</small>
            {!growthReview.metrics.mature_growth_work.rows.length && <p>Пока нет записанных действий по сохранённым гипотезам.</p>}
            {growthReview.metrics.mature_growth_work.rows.map(r=><article key={r.work_fact_id} className="timeline-row">
              <strong>Обращение № {r.lead_id.slice(-8)}</strong><p>Разбор запланирован. {r.qualification_fact_id ? "Последующая квалификация подтверждена." : "Последующая квалификация не зафиксирована в окне."}</p>
              {r.unconfirmed_capture_orders===undefined ? <p role="status">Точная хронология платежей не подтверждена этой версией сервера. Обновите отчёт после выпуска.</p> : <>
                <p>Последующих подтверждённых оплат: {r.captured_orders}; актуально подтверждённых заказов: {r.currently_eligible_orders}.</p>
                <p>Заказов без пригодного подтверждения оплаты в окне: {r.unconfirmed_capture_orders}. Это не доказанные потери.</p>
                {r.unconfirmed_capture_order_ids.map(id=><button type="button" className="ghost" key={id} disabled={!orders.some(order=>order.order_id===id && order.lead_id===r.lead_id)}
                  onClick={()=>{setSelectedId(id);void reviewGrowth(id);}}>Сверить доказательства заказа № {id.slice(-8)}</button>)}
                {r.unconfirmed_capture_orders>20 && (()=> {
                  const work=growthReview.metrics.mature_growth_work;
                  if(!work.history_page || work.capture_page===undefined) return <small>Показаны первые 20 заказов. Для продолжения обновите версию сервера.</small>;
                  const page=work.capture_page?.work_fact_id===r.work_fact_id?work.capture_page.page:0;
                  const load=p=>void reviewGrowth(null,0,null,work.history_page.page,work.history_page.revision,r.work_fact_id,p);
                  return <div role="group" aria-label="Страницы неподтверждённых заказов">
                    <small>Заказы: страница {page+1} из {Math.ceil(r.unconfirmed_capture_orders/20)}.</small>
                    <button type="button" className="ghost" disabled={busy||page===0} onClick={()=>load(page-1)}>Предыдущие заказы</button>
                    <button type="button" className="ghost" disabled={busy||(page+1)*20>=r.unconfirmed_capture_orders} onClick={()=>load(page+1)}>Следующие заказы</button>
                  </div>;
                })()}
                {r.unconfirmed_capture_order_ids.some(id=>!orders.some(order=>order.order_id===id && order.lead_id===r.lead_id)) && <small>Обновите список заказов перед сверкой.</small>}
              </>}
              {growthReview.metrics.observed_at_ms < r.window_end_ms && <small>30-дневное окно наблюдения ещё открыто. Итог преждевременен.</small>}
              <small>Гипотеза: {r.hypothesis_id}. Факт работы: {r.work_fact_id}. {r.qualification_fact_id ? "Факт квалификации: "+r.qualification_fact_id : ""}</small>
              <button type="button" className="ghost" disabled={!leads.some(l=>l.lead_id===r.lead_id)} onClick={()=>void showLeadContext(r.lead_id)}>Открыть обращение из истории</button>
            </article>)}
            {growthReview.metrics.mature_growth_work.history_page ? (()=> {
              const {page,total,revision}=growthReview.metrics.mature_growth_work.history_page;
              return <><p>Страница {page+1} из {Math.max(1,Math.ceil(total/50))}; всего действий {total}.</p>
                <div role="group" aria-label="Страницы истории действий">
                  <button type="button" className="ghost" disabled={busy || page===0} onClick={()=>void reviewGrowth(null,0,null,page-1,revision)}>Назад</button>
                  <button type="button" className="ghost" disabled={busy || (page+1)*50>=total} onClick={()=>void reviewGrowth(null,0,null,page+1,revision)}>Далее</button>
                </div></>;
            })() : growthReview.metrics.mature_growth_work.limited && <small>Показаны последние 50 действий. Для продолжения обновите версию сервера.</small>}
          </section>}
          <div aria-label="Фактически зафиксированные потери обращений">
            <h4>Последний этап перед потерей</h4>
            <small>Только текущие обращения со статусом «потерян» в CRM. Показан последний фактически записанный этап перед переходом, не причина отказа и не потерянные деньги. После возобновления обращения оно исключается из этой группы.</small>
            {!Object.keys(growthReview.metrics.loss_stage_review).length && <p>Нет обращений, отмеченных потерянными.</p>}
            {Object.entries(growthReview.metrics.loss_stage_review).sort((a,b)=>b[1].length-a[1].length).map(([stage, rows]) => <details key={stage}>
              <summary>{stage === "unknown" ? "Предыдущий этап не подтверждён" : STAGE_TITLE[stage]}: {rows.length}</summary>
              {rows.map(row => <article key={row.lead_id} className="timeline-row">
                <span>{row.channel} · {row.archived ? "Архивировано" : "Требует разбора"}; {row.fact_id ? "Статус подтверждён историей CRM" : "Доказательство перехода недоступно"}.</span>
                <button type="button" className="ghost" disabled={!leads.some(lead=>lead.lead_id===row.lead_id)}
                  onClick={() => { if (focusedLead!==row.lead_id) void showLeadContext(row.lead_id); }}>Открыть обращение № {row.lead_id.slice(-8)}</button>
              </article>)}
            </details>)}
          </div>
          <div aria-label="Причины блокировки коммерческого результата">
            <h4>Заказы, требующие проверки</h4>
            <small>Это наблюдаемые препятствия, а не доказанная потеря денег. Суммы — только оплаты с доступным подтверждением PSP; нет прогноза прибыли или суммы возврата.</small>
            {!Object.keys(growthReview.metrics.order_review_by_blocker).length ? <p>Нет заказов с блокировкой готовности.</p> : null}
            {Object.entries(growthReview.metrics.order_review_by_blocker).map(([reason, group]) => <details key={reason}>
              <summary>{ORDER_REVIEW_TITLE[reason]}: {group.order_ids.length}</summary>
              <p>Подтверждённые оплаты в этой группе: {displayAmounts(group.verified_minor_by_currency)}.</p>
              {group.order_ids.map(id => <button key={id} type="button" className="ghost"
                disabled={!orders.some(order => order.order_id === id)} onClick={() => { setSelectedId(id); void reviewGrowth(id); }}>
                Проверить заказ № {id.slice(-8)}
              </button>)}
              {group.order_ids.some(id => !orders.some(order => order.order_id === id)) ? <small>Обновите список заказов, чтобы открыть новые записи.</small> : null}
            </details>)}
          </div>
          <div aria-label="Историческая проверка квалификации">
            <h4>Исторический ориентир по обращениям</h4>
            <small>Два непересекающихся периода от 90 до 60 и от 60 до 30 дней назад. Считаем одну полную оплату с подтверждением платёжной системы, зафиксированным по связанному обращению в первые 30 дней; это групповая частота подтверждённых оплат, не маржа и не оценка качества канала.</small>
            {!growthReview.metrics.buyer_qualification.proof_available ? <p>Платёжные доказательства недоступны; ориентир не рассчитывается.</p> : null}
            {growthReview.metrics.buyer_qualification.channels.map(row => <article className="timeline-row" key={row.channel}>
              <strong>{row.channel}</strong>
              <span>Ранний период: {row.older_captures} из {row.older_leads}; контрольный: {row.recent_captures} из {row.recent_leads}.</span>
              <span>{row.historical_capture_rate === null ? "Данных недостаточно или история неустойчива; оценки нет." : `Контрольный исторический ориентир: ${Math.round(row.historical_capture_rate * 100)}%.`}</span>
              {row.unverified_money_leads > 0 ? <small>Недостаточно однозначных доказательств создания обращения или оплаты в срок: {row.unverified_money_leads}. Не считаем отказами.</small> : null}
            </article>)}
            <QualificationCalibration proof={growthReview.metrics.buyer_qualification.calibration_readiness} />
            <QualificationDrafts apiBase={apiBase} apiKey={apiKey} tenantId={tenantId} businessId={businessId}
              qualification={growthReview.metrics.buyer_qualification} getJson={getJson} postJson={postJson} />
            {!growthReview.metrics.buyer_qualification.channels.length ? <p>Исторических связанных обращений пока нет.</p> : null}
          </div>
        </> : null}
      </div> : null}

      {loaded ? (
        <form onSubmit={createOrder} aria-label="Подготовить заказ по обращению">
          <h3>Подготовить платное предложение</h3>
          <label>Обращение клиента
            <select value={selectedLead} onChange={(event) => {
              setSelectedLead(event.target.value);
              pendingRequest.current = null;
            }}>
              <option value="">Выберите реальное обращение</option>
              {leads.filter((lead) => lead.lifecycle_status === "active").map((lead) => (
                <option key={lead.lead_id} value={lead.lead_id}>
                  {lead.channel === "event_registration" ? "Вебинар № " + lead.lead_id.slice(-8) : lead.channel} · {lead.customer_id} · {lead.sales_stage || "новый"}
                </option>
              ))}
            </select>
          </label>
          {offeringPage?<div role="group" aria-label="Страницы каталога товаров и услуг">
            <p>Страница {offeringPage.page+1} из {Math.max(1,Math.ceil(offeringPage.total/OFFERING_PAGE_SIZE))}; всего {offeringPage.total}.</p>
            <button type="button" className="ghost" disabled={busy||offeringPage.page===0} onClick={()=>void changeOfferingPage(offeringPage.page-1)}>Предыдущая страница предложений</button>
            <button type="button" className="ghost" disabled={busy||(offeringPage.page+1)*OFFERING_PAGE_SIZE>=offeringPage.total||offeringPage.page===MAX_OFFERING_PAGE} onClick={()=>void changeOfferingPage(offeringPage.page+1)}>Следующая страница предложений</button>
            {offerPageBusy?<p>Получаем страницу предложений…</p>:offerPageNotice?<p role="status">{offerPageNotice}</p>:null}
          </div>:null}
          <label>Товар, услуга или опубликованная платная программа
            <select value={selectedProgram} disabled={offerPageBusy} onChange={(event) => {
              setSelectedProgram(event.target.value);
              pendingRequest.current = null;
            }}>
              <option value="">Выберите предложение</option>
              {offerings.map(item => <option key={"offering:" + item.id} value={"offering:" + item.id} disabled={!item.quote}>{item.title}{!item.quote ? (item.quote_unavailable_reason === "commercial_scope_offering_unavailable" ? " · направление недоступно" : " · цена не подтверждена") : ""}</option>)}
              {programs.map((program) => (
                <option key={program.id} value={program.id}>{program.title}</option>
              ))}
            </select>
          </label>
          <label>Предложение с проверенной серверной ценой
            <select value={selectedOffer} disabled={!selectedProgram || quoteBusy || offerPageBusy}
              onChange={(event) => {
                setSelectedOffer(event.target.value);
                pendingRequest.current = null;
              }}>
              <option value="">{quoteBusy ? "Получаем цены…" : "Выберите предложение"}</option>
              {offers.map((offer) => (
                <option key={quoteChoiceKey(offer,offers)} value={quoteChoiceKey(offer,offers)}>
                  {offer.offer_id} · {money(offer.amount_minor, offer.currency)}
                </option>
              ))}
            </select>
          </label>
          {quote ? <p>Цена в каталоге: <strong>{money(quote.amount_minor, quote.currency)}</strong></p> : null}
          {!leads.some((lead) => lead.lifecycle_status === "active") ?
            <p className="muted-text">Нет действующих обращений: сначала нужен настоящий входящий диалог.</p> : null}
          {!programs.length && !offerings.some(o => o.quote) && !offerPageBusy && !offeringsUnavailable ?
            <p className="muted-text">{offeringPage?.total>OFFERING_PAGE_SIZE?"На этой странице нет предложений с подтверждённой стоимостью.":"Нет предложений с подтверждённой стоимостью."}</p> : null}
          {offeringsUnavailable ? <p className="muted-text">Каталог товаров и услуг не подтверждён; подготовка таких заказов недоступна.</p> : null}
          {selectedProgram && !quoteBusy && !offers.length ?
            <p className="muted-text">Для выбранного товара, услуги или программы не найдено разрешённой цены.</p> : null}
          {existingOpenSale ? <p className="muted-text">Для этого клиента и предложения уже есть
            активный заказ. Откройте существующий счёт вместо создания дубликата.</p> : null}
          <button type="submit" disabled={busy || quoteBusy || !liveLead || !quote || existingOpenSale}>
            {busy ? "Сохраняем…" : "Создать заказ и счёт"}
          </button>
        </form>
      ) : null}
      <section aria-label="Атрибуция продаж">
        <h3>Источники продаж и потери</h3>
        <button type="button" className="ghost" disabled={busy || report?.pending || !apiKey} onClick={() => void loadReport()}>Проверить атрибуцию и экономику</button>
        {report?.pending ? <p>Обновляем отчёт. Прежние суммы скрыты до подтверждения.</p> : report?.error ? <p role="alert">Отчёт недоступен: {report.error}</p> : report ? <>
          <p>Платёжная система подтвердила историческое получение средств по {report.externally_verified_order_count} заказам.
            Привязка этих оплат к рекламируемому продукту не доказана. Не считаем их прибыльными продажами.</p>
          <ul>{Object.entries(report.verified_gross_captured_minor_by_currency || {}).map(([currency, amount]) =>
            <li key={currency}>Исторически получено: {money(amount, currency)}</li>)}</ul>
          {report.legacy_payment_provenance_unknown_order_count > 0 ? <><p>Исторические оплаты без подтверждённого признака боевого кабинета не включены в подтверждённую сумму.</p>
            <ul>{Object.entries(report.legacy_payment_provenance_unknown_minor_by_currency || {}).map(([currency, amount]) =>
              <li key={currency}>Режим исторической оплаты не установлен: {money(amount, currency)}. Требуется сверка.</li>)}</ul></> : null}
          <p>Подтверждённая сумма возвратов и чистая выручка неизвестны.</p>
          <p>Внутренние записи владельца, все наблюдаемые события. Они не являются подтверждением платёжной системы или рекламной конверсией.</p>
          <label>Проданный продукт (только денежные записи)
            <select value={reportFilter} onChange={(e) => setReportFilter(e.target.value)}>
              <option value="">Все учтённые продукты</option>
              {[...new Set(report.first_party_attribution.money.map(r => r.offering_id).filter(Boolean))].map(id =>
                <option key={id} value={id}>{id}</option>)}
            </select>
          </label>
          <ul>{report.first_party_attribution.money.filter(r => !reportFilter || r.offering_id === reportFilter).map((r, i) =>
            <li key={i}>{r.offering_id || "Продукт не определён"} · {r.direction_id || "Направление не определено"} ·
              {{attributed: "Прямая атрибуция", cross_sell: "Перекрёстная продажа", ambiguous: "Неоднозначный источник", unattributed: "Источник не установлен"}[r.status] || r.status}
              {r.source_campaign_id ? " · Кампания " + r.source_campaign_id : ""}
              {r.advertised_offering_id ? " · Рекламировался " + r.advertised_offering_id : ""}
              · Учтено {money(r.captured_minor, r.currency)} · Возвраты {money(r.refunded_minor, r.currency)}
              · Чистая сумма учёта {money(r.net_recorded_minor, r.currency)}</li>)}</ul>
          <h4>Все промокампании (общий срез, не фильтруется по продукту)</h4>
          <ul>{report.first_party_attribution.funnels.map(r => <li key={r.promotion_id}>
            Кампания {r.promotion_id}: открыли {r.opened}, записались {r.booked}, открыли без записи {r.opened_not_booked},
            записались без зафиксированной оплаты {r.booked_without_recorded_payment}.
          </li>)}</ul>
          <AdvertisingReconciliation report={report} tenantId={tenantId} businessId={businessId}/>
        </> : null}
      </section>
      {loaded && !leads.length ? (
        <p className="empty-state">Связанных с реальными диалогами лидов пока нет.</p>
      ) : null}
      {leads.length ? (
        <>
          <h3>Обращения и этапы продаж</h3>
          <ul>{leads.map((lead) => (
            <li key={lead.lead_id}>
              <button type="button" className="ghost"
                aria-expanded={focusedLead === lead.lead_id} disabled={!loaded || busy}
                onClick={() => void showLeadContext(lead.lead_id)}>
                {lead.channel} · {lead.sales_stage || "этап не определён"} ·
                {" "}{lead.lifecycle_status === "archived" ? "закрыт" : "активен"}
              </button>
              <small className="commercial-lead-identity"> Клиент: {lead.customer_id} · Диалог: {lead.conversation_id}</small>
              {leadWork && lead.lifecycle_status === "active" && focusedLead === lead.lead_id ? (
                <LeadWorkControls key={lead.lead_id+":"+lead.updated_at_ms+":"+leadWork.business_timezone+":"+(growthSelection?.fingerprint||"")} growthSelection={growthSelection?.leadId===lead.lead_id ? growthSelection.fingerprint:null} lead={lead} work={leadWork} apiBase={apiBase} auth={auth} postJson={postJson} readbackBlocked={!loaded || busy}
                  onDone={() => { ++reviewGeneration.current; ++contextGeneration.current; setGrowthReview(null); setGrowthSelection(null); setFocusedLead(""); setLeadContext(null); setLeadContextError(""); setNotice("Изменение подтверждено сервером."); void refresh(); }}
                  onUncertain={() => { setNotice("Результат команды не подтверждён. Сверяем текущую карточку с сервером; повторно команду не отправляли. После чтения откройте обращение снова."); setGrowthSelection(null); setFocusedLead(""); setLeadContextError(""); void refresh(); }}
                  findFollowupApproval={findFollowupApproval} />
              ) : null}
              {focusedLead===lead.lead_id && leadWork?.tenant_id===tenantId && leadWork.business_id===businessId && leadWork.ops?.includes("crm_take") && <LeadNotesHistory key={[tenantId,businessId,leadWork.actor_id,lead.lead_id,lead.updated_at_ms].join(":")} lead={lead} work={leadWork} endpoint={endpoint} auth={auth} getJson={getJson} disabled={!loaded||busy} onRefresh={()=>void refresh()}/>}
              {focusedLead === lead.lead_id && leadContextError ? (
                <div className="error-box inline-error" role="alert">{leadContextError}</div>
              ) : null}
              {focusedLead === lead.lead_id && leadContext?.lead_id === lead.lead_id ? (
                <div className="recovery-box">
                  <p>Сообщений в канонической истории: {leadContext.inbound_message_count}</p>
                  <p>Актуальный этап: {leadContext.sales_stage}</p>
                  <p>Этап по подтверждённой истории: {STAGE_TITLE[leadContext.advisory.derived_stage]}.</p>
                  {leadContext.sales_stage === "won" && leadContext.advisory.derived_stage !== "won" ? <p>Отметка стадии не является подтверждением покупки.</p> : null}
                  <small>Ориентир по каналу выше не меняет этап и не даёт разрешения на контакт. Решение владельца проходит существующие согласования.</small>
                  <p>Связанных заказов: {leadContext.orders.length}</p>
                  <p>{leadContext.lead_active && leadContext.customer_active &&
                      leadContext.conversation_open ?
                    "История актуальна для предложения; внешнее действие требует Policy и Execution." :
                    "Клиент, лид или диалог закрыт. Предложение заблокировано."}</p>
                  <CommercialEngagementReview key={leadContext.context_fingerprint} context={leadContext} endpoint={endpoint} auth={auth} postJson={postJson}
                    onReread={()=>void showLeadContext(lead.lead_id,growthSelection?.leadId===lead.lead_id?growthSelection.fingerprint:null,true)}/>
                </div>
              ) : null}
            </li>
          ))}</ul>
        </>
      ) : null}
      {loaded && !orders.length ?
        <p className="empty-state">Подтверждённых коммерческих заказов пока нет.</p> : null}
      {orders.length ? (
        <>
          {COMMERCIAL_RECONCILIATION ? <div className="commercial-reconciliation">
            <button type="button" className="ghost" disabled={busy} onClick={async () => {
              const generation = ++reconciliationGeneration.current;
              setReconciliation(null);
              try {
                const report = await getJson(endpoint + "/reconciliation", auth);
                if (generation !== reconciliationGeneration.current) return;
                const validated = reconcilePresentation(report, tenantId, businessId, orders);
                setReconciliation({ auth, tenantId, businessId, value: validated || { error: "Ответ не совпадает с текущими счетами. Обновите список заказов." } });
              } catch (reason) {
                if (generation === reconciliationGeneration.current) setReconciliation({ auth, tenantId, businessId, value: { error: reason.message || "ошибка сети" } });
              }
            }}>Сверить счета с платёжной системой</button>
            {reconciliation ? (reconciliation.error ? <p role="alert">Сверка не выполнена: {reconciliation.error}</p>
              : reconciliation.clean ? <p role="status">Расхождений нет. Проверено счетов: {reconciliation.invoicesChecked}.</p>
              : <ul role="status">{reconciliation.incompleteOrderIds.map(id => <li key={"incomplete-"+id}>Незавершённый исходный счёт: <button type="button" className="ghost" onClick={()=>{++reviewGeneration.current;setGrowthReview(null);setSelectedId(id);}}>Открыть заказ {id}</button>.</li>)}{reconciliation.drifts.map(d => <li key={d.key}>{DRIFT_LABELS[d.kind]}{d.orderId ? <> · <button type="button" className="ghost" onClick={()=>{++reviewGeneration.current;setGrowthReview(null);setSelectedId(d.orderId);}}>Открыть заказ {d.orderId}</button></> : null}{d.currencies.length ? ": "+d.currencies.join(", ") : null}{d.deltaMinor!==null ? `: ${Math.abs(d.deltaMinor)} мин. ед. ${d.currency}` : ": сумма не установлена"}. Это расхождение учёта, не убыток или прибыль.</li>)}</ul>) : null}
          </div> : null}
          <h3>Сохранённые заказы</h3>
          <p className="muted-text">Заказов: {orders.length}. Это не количество оплаченных продаж.</p>
          <ul>{orders.map((order) => (
            <li key={order.order_id}>
              <button type="button" className="ghost"
                aria-expanded={selectedId === order.order_id}
                onClick={() => {
                  ++reviewGeneration.current; setGrowthReview(null);
                  setSelectedId((current) => current === order.order_id ? "" : order.order_id);
                }}>
                {money(order.amount_minor, order.currency)} · {order.status === "cancelled" ? "Отменён · " : order.status === "fulfilled" ? "Отмечен исполненным · " : ""}{paymentText(order)}
              </button>
              {selected?.order_id === order.order_id ? (
                <div className="recovery-box">
                  <p><strong>Заказ:</strong> {order.order_id}</p>
                  <p><strong>{order.invoice_status==="not_created" ? "Ожидаемый счёт:" : "Счёт:"}</strong> {order.invoice_id}</p>
                  <p><strong>Предложение:</strong> {order.offering_title || order.offer_id}</p>
                  <p><strong>Учтено в Billing:</strong> {money(order.paid_minor, order.currency)}</p>
                  {order.status==="active" && ["not_created","draft"].includes(order.invoice_status) ? <button type="button" disabled={busy} onClick={()=>void recoverOrderInvoice(order)}>Восстановить исходный счёт</button> : null}
                  <div aria-label="Доказательства коммерческого результата">
                    <button type="button" className="ghost" disabled={busy || growthReview?.pending || ["not_created","draft"].includes(order.invoice_status)} onClick={() => void reviewGrowth(order.order_id)}>Проверить атрибуцию</button>
                    {growthReview?.orderId === order.order_id && growthReview.error ? <p role="alert">{growthReview.error}</p> : null}
                    {costAttempt?.orderId===order.order_id?<section className="conversion-readiness" aria-label="Восстановление подтверждения расходов">
                      <p role="status">{costReadCurrent&&costAttempt.state==="retry"?"Сервер подтвердил прежнюю запись. Можно повторить только тот же запрос с прежним ключом.":
                        costReadCurrent&&costAttempt.state==="conflict"?"Доказательства или запись изменились. Прежний запрос не будет повторён.":"Сохранение не подтверждено. Сначала сверьте серверную запись."}</p>
                      <details><summary>Прежняя подтверждённая классификация</summary><ul>{Object.entries(JSON.parse(JSON.parse(costAttempt.body).payload.arg).costs).map(([k,entries])=>
                        <li key={k}>{ORDER_COST_LABELS[k]}: {entries===null?"неизвестно":entries.length===0?"явно 0":entries.map(e=>e.expense_id||money(e.amount_minor,order.currency)).join("; ")}</li>)}</ul></details>
                      <button type="button" disabled={busy||growthReview?.pending} onClick={()=>void reviewGrowth(order.order_id)}>Сверить сохранение расходов</button>
                      {costReadCurrent&&costAttempt.state==="retry"?<button type="button" disabled={busy} onClick={retryCost}>Повторить подтверждение прежнего запроса</button>:null}
                      {costReadCurrent&&costAttempt.state==="conflict"?<button type="button" disabled={busy} onClick={closeCost}>Закрыть прежний запрос</button>:null}
                    </section>:null}
                    {costAttempt&&costAttempt.orderId!==order.order_id?<p>Сначала сверьте незавершённое подтверждение расходов другого заказа.</p>:null}
                    {growthReview?.orderId === order.order_id && growthReview.attribution ? <>
                      <p>{growthReview.attribution.verified && growthReview.attribution.current_payment_eligible ? "Оплата и исполнение подтверждены" : "Полный актуальный результат не подтверждён"}.</p>
                      <p>{growthReview.attribution.first_party_origin.status === "verified_first_party"
                        ? "Подтверждённое исходное обращение: " + growthReview.attribution.first_party_origin.channel
                        : "Точное исходное обращение не подтверждено; последующие сообщения не считаются источником."}.</p>
                      <p>Платёж по связанному заказу: {growthReview.attribution.financial_evidence.verified_capture_minor === null
                        ? "сумма не подтверждена PSP"
                        : money(growthReview.attribution.financial_evidence.verified_capture_minor, growthReview.attribution.financial_evidence.currency)}.</p>
                      {growthReview.attribution.financial_evidence.verified_capture_minor !== null &&
                        growthReview.attribution.financial_evidence.current_eligible_minor === null
                        ? <p>Историческая сумма не подтверждает текущую пригодность оплаты; проверка возврата или статуса обязательна.</p> : null}
                      {growthReview.attribution.owner_cost_statement ? <OwnerCostStatementPanel key={growthReview.attribution.owner_cost_statement.statement_id||growthReview.attribution.owner_cost_statement.anchor||"unknown"} statement={growthReview.attribution.owner_cost_statement} order={order} money={money} busy={busy||!!costAttempt} onConfirm={(request,refs)=>saveOrderCosts(order,growthReview.attribution.owner_cost_statement,request,refs)} onReadPage={(kind,page)=>readCostPage(order,growthReview.attribution.owner_cost_statement,kind,page)}/> : <p>Расходы по этому обращению не подтверждены. Маржа и прибыль не рассчитаны.</p>}
                      {growthReview.attribution.conversion_export.first_party_candidate ? <div className="conversion-readiness" aria-label="Готовность подтверждённой конверсии">
                        <p>{growthReview.attribution.conversion_export.first_party_candidate.status === "verified_first_party"
                          ? "Внутренний результат подтверждён: кандидат на передачу, без разрешения отправки."
                          : "Внутренний результат пока не готов к передаче."}</p>
                        {growthReview.attribution.conversion_export.first_party_candidate.blockers.length ? <ul>{growthReview.attribution.conversion_export.first_party_candidate.blockers.map(reason => <li key={reason}>{({missing_interaction:"Не подтверждено исходное обращение",missing_customer:"Не подтверждён клиент",missing_conversion:"Не подтверждён заказ",missing_payment:"Нет подтверждённой оплаты",missing_outcome:"Нет подтверждённого исполнения",payment_not_currently_eligible:"Актуальность оплаты не подтверждена",outcome_not_verified:"Итог не подтверждён"})[reason]}</li>)}</ul> : <p>Ключ результата: <code>{growthReview.attribution.conversion_export.first_party_candidate.dedup_key}</code></p>}
                        <p>Отдельное согласие на передачу рекламной системе и рекламный идентификатор не подтверждены. Подключение рекламного кабинета само по себе не даёт разрешения; транспорт конверсий в доступных коннекторах отсутствует.</p>
                        <details><summary>Доступность передачи по площадкам</summary><p>Конкретный рекламный аккаунт для получения конверсий не верифицирован.</p><ul>{growthReview.attribution.conversion_export.destination.provider_contracts.map(provider => <li key={provider.provider}>{provider.provider}: {provider.connector_status === "implemented" ? "коннектор реализован" : "коннектор не реализован"}; передача конверсий не поддерживается.</li>)}</ul></details>
                      </div> : null}
                      <p>Конверсия не отправлена в рекламный кабинет: нет проверенного рекламного идентификатора, согласия на передачу и настроенного получателя.</p>
                      <p>Уровень доказательства: {growthReview.attribution.causality_level === "correlated" ? "корреляция, не причинная связь" : growthReview.attribution.causality_level}.</p>
                      <p>Недостающие звенья: {growthReview.attribution.missing_chain.join(", ") || "нет"}.</p>
                      <p>{growthReview.attribution.learning_eligible ? "Допустим для обучения по правилам сервера" : "Обучение не разрешено"}; прибыль не подтверждена.</p>
                    </> : null}
                  </div>

                  {ORDER_PAYMENT_STORY && order.story && Array.isArray(order.story.steps) ? (
                    <div className="order-payment-story">
                      <p><strong>История:</strong> {STORY_STATES[order.story.state] || order.story.state}</p>
                      <ol>{order.story.steps.map((item) => (
                        <li key={item.step}>{item.done ? "✓" : "○"} {STORY_STEPS[item.step] || item.step}</li>
                      ))}</ol>
                      {order.story.counts_as_revenue ? null : <small>Актуальное поступление не подтверждено. Чистая выручка и прибыль здесь не рассчитаны.</small>}
                    </div>
                  ) : null}
                  {order.checkout_supported === false ? <p className="muted-text">Оплата и исполнение пока не подключены для этого предложения. Счёт не означает подтверждённую продажу.</p> : null}
                  {order.checkout_supported !== false && order.status === "active" && order.invoice_status === "issued" && order.paid_minor === 0 ? (
                    <button type="button" className="ghost" disabled={busy}
                      onClick={() => void startCheckout(order)}>Получить ссылку PSP</button>
                  ) : null}
                  {order.status === "active" && order.invoice_status === "issued" &&
                  order.paid_minor === 0 && checkoutLinks[order.order_id] ? (
                    <div>
                      <p><a href={checkoutLinks[order.order_id]} target="_blank"
                        rel="noopener noreferrer">Перейти к защищённой оплате</a></p>
                      <button type="button" className="ghost" disabled={busy}
                        onClick={() => void reconcilePayment(order)}>Сверить платёж с PSP</button>
                    </div>
                  ) : null}
                  {order.provider_verified === true && ["paid", "credited"].includes(order.invoice_status) ? (
                    <button type="button" className="ghost" disabled={busy}
                      onClick={() => void reconcilePayment(order)}>Сверить платёж с PSP</button>
                  ) : null}
                  {order.program_id && (enrollmentChecks[order.order_id] || (order.provider_verified && order.current_payment_eligible && order.status === "active")) &&
                    leads.some(l => l.lead_id === order.lead_id && l.channel === "event_registration") ?
                    <button className="primary" type="button" disabled={busy} onClick={() => enrollBuyer(order, Boolean(enrollmentChecks[order.order_id]))}>
                      {enrollmentChecks[order.order_id] ? "Сверить зачисление" : "Открыть участнику уроки"}
                    </button> : null}
                  <p>Пока сервер не подтвердил PSP и исполнение, продажа не считается завершённой.</p>
                </div>
              ) : null}
            </li>
          ))}</ul>
        </>
      ) : null}
    </section>
  );
}
