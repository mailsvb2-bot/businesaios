import { useCallback, useEffect, useMemo, useRef, useState } from "react";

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
  invoice_not_paid: "Счёт не подтверждён полностью", order_not_active: "Заказ неактивен",
  psp_not_verified: "Оплата не подтверждена PSP"
};
const STAGE_TITLE = { new: "новый", discovered: "новый", engaged: "контакт подтверждён", need_known: "потребность зафиксирована", checkout: "переход к оплате", contacted: "связались", qualified: "квалифицирован", offer_presented: "предложение отправлено",
  won: "сделка", lost: "отказ", do_not_contact: "не беспокоить" };
const qualificationCounts = (row) => [row.older_leads, row.older_captures, row.recent_leads, row.recent_captures, row.unverified_money_leads]
  .every(v => Number.isSafeInteger(v) && v >= 0) && row.older_captures <= row.older_leads && row.recent_captures <= row.recent_leads;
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
function LeadWorkControls({ lead, work, apiBase, auth, postJson, onDone, findFollowupApproval, readbackBlocked }) {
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
  const [nextAt, setNextAt] = useState("");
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
    const revisionWork = ["crm_take", "crm_assign", "crm_note", "crm_stage"].includes(op);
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
        op === "crm_stage" ? receipt?.sales_stage === data.stage : op === "crm_note" ? true : receipt?.next_contact_at_ms === data.next_contact_at_ms;
      const verifiedWork = resultStatus === "verified" && receipt?.lead_id === lead.lead_id && Number.isSafeInteger(receipt.updated_at_ms) &&
        expected && (!revisionWork || receipt.updated_at_ms > data.expected_updated_at_ms);
      const ok = verifiedWork;
      setStatus(ok ? "Сохранено." : `Не сохранено: ${outcome?.reason || outcome?.status || "отказ"}`);
      if (ok) slot.current = null;
      if (ok) onDone();
      return ok;
    } catch (reason) {
      if (!mounted.current) return;
      // Only a definitive rejection on the first attempt can clear its key.
      const http = Number(reason?.httpStatus || 0);
      if (isFollowup && !recovery && reason?.serverResponded === true && [400, 401, 403, 422].includes(http)) {
        if (saveRecovery(null)) slot.current = null;
        setStatus("Команда отклонена сервером. Внешнее действие не подтверждено.");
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
      <p>Ответственный: {lead.assignee || "не назначен"} · Следующий контакт: {lead.next_contact_at_ms ? new Date(lead.next_contact_at_ms).toLocaleString("ru-RU") : "не задан"}</p>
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
      <form onSubmit={(e) => { e.preventDefault(); void run("crm_next", { next_contact_at_ms: nextAt ? new Date(nextAt).getTime() : null }); }}>
        <label>Следующий контакт<input type="datetime-local" value={nextAt} onChange={(e) => setNextAt(e.target.value)} /></label>
        <button type="submit" className="ghost">{nextAt ? "Запланировать" : "Снять"}</button>
      </form>
      {(lead.notes || []).length ? <ul>{lead.notes.map((n, i) => <li key={i}><small>{new Date(n.at_ms).toLocaleString("ru-RU")} · {n.by || "—"}:</small> {n.text}</li>)}</ul> : null}
      </> : null}
      {status ? <p role="status">{status}</p> : null}
    </div>
  );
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
  const [reconciliation, setReconciliation] = useState(null);
  const [report, setReport] = useState(null);
  const [reportFilter, setReportFilter] = useState("");
  const reportGeneration = useRef(0);
  const loadReport = async () => {
    const generation = ++reportGeneration.current;
    setReport(null);
    try {
      const result = await getJson(endpoint + "/funnel-metrics", auth);
      if (generation !== reportGeneration.current) return;
      if (result?.tenant_id !== tenantId || result?.business_id !== businessId || !result.first_party_attribution?.owner_recorded_only) {
        throw new Error("нет подтверждённого отчёта");
      }
      setReport(result);
    } catch (reason) {
      if (generation === reportGeneration.current) setReport({error: reason.message || "ошибка чтения"});
    }
  };
  const [growthReview, setGrowthReview] = useState(null);
  const reviewGeneration = useRef(0);
  const [leads, setLeads] = useState([]);
  const [leadWork, setLeadWork] = useState(null);
  const [programs, setPrograms] = useState([]);
  const [offerings, setOfferings] = useState([]);
  const [offeringsUnavailable, setOfferingsUnavailable] = useState(false);
  const [selectedLead, setSelectedLead] = useState("");
  const [selectedProgram, setSelectedProgram] = useState("");
  const [selectedOffer, setSelectedOffer] = useState("");
  const [offers, setOffers] = useState([]);
  const [quoteBusy, setQuoteBusy] = useState(false);
  const [checkoutLinks, setCheckoutLinks] = useState({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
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
    ++reviewGeneration.current;
    ++contextGeneration.current;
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
      const serviceReady = serviceResponse?.tenant_id === tenantId && serviceResponse?.business_id === businessId && Array.isArray(serviceResponse.offerings);
      if (!Array.isArray(programResponse?.programs) && !serviceReady) throw new Error("Каталог предложений недоступен");
      setOfferingsUnavailable(!serviceReady);
      setOfferings(serviceReady ? serviceResponse.offerings.filter(o => o?.id && o.quote?.offering_id === o.id &&
        o.quote.offer_id === o.id && Number.isSafeInteger(o.quote.amount_minor) && o.quote.amount_minor > 0 &&
        o.quote.currency === "RUB" && /^[a-f0-9]{64}$/.test(o.quote.fingerprint)) : []);
      setOrders(data.orders);
      setLeads(leadResponse.leads);
      setLeadWork(leadResponse.work && Array.isArray(leadResponse.work.stages) ? leadResponse.work : null);
      setPrograms((programResponse?.programs || []).filter((item) =>
        item?.id && item.status === "active" && item.access_mode === "paid"));
      setLoaded(true);
    } catch (reason) {
      if (isCurrent()) {
        setError("Не удалось прочитать канонические данные: " +
          (reason?.message || "ошибка сети") + ". Повторите чтение перед новым действием.");
        setLoaded(false);
      }
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }, [apiBase, apiKey, auth, endpoint, getJson, initialGetJson, tenantId, businessId]);

  useEffect(() => {
    const controller = new AbortController();
    reportGeneration.current++;
    setReport(null);
    setReportFilter("");
    setOrders([]);
    setLeads([]);
    setPrograms([]);
    setOfferings([]); setOfferingsUnavailable(false);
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
    if (apiKey) void refresh(controller.signal, true);
    return () => {
      reportGeneration.current++;
      controller.abort();
      ++refreshGeneration.current;
      ++reviewGeneration.current;
      ++contextGeneration.current;
    };
  }, [apiKey, refresh]);

  useEffect(() => {
    let active = true;
    setOffers([]);
    setSelectedOffer("");
    if (!selectedProgram || !apiKey) return () => { active = false; };
    if (selectedProgram.startsWith("offering:")) {
      const owned = offerings.find(item => "offering:" + item.id === selectedProgram);
      setQuoteBusy(false);
      if (owned) setOffers([owned.quote]);
      return () => { active = false; };
    }
    setQuoteBusy(true);
    getJson(endpoint + "/offers/" + encodeURIComponent(selectedProgram), auth)
      .then((result) => {
        if (!active) return;
        if (result?.program_id !== selectedProgram || !Array.isArray(result.offers) ||
            result.offers.some((offer) => !offer.offer_id ||
              !Number.isSafeInteger(offer.amount_minor) || offer.amount_minor <= 0 ||
              !offer.currency || !offer.fingerprint)) {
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
  const quote = offers.find((item) => item.offer_id === selectedOffer);
  const existingOpenSale = Boolean(liveLead && quote && orders.some((order) =>
    order.lead_id === liveLead.lead_id &&
    order.customer_id === liveLead.customer_id &&
    (quote.offering_id ? order.offering_id === quote.offering_id : order.program_id === selectedProgram) && order.offer_id === quote.offer_id &&
    order.status === "active" &&
    ["issued", "partially_paid", "paid"].includes(order.invoice_status)));
  const money = (minor, currency) => !Number.isSafeInteger(minor) ? "Сумма не подтверждена" :
    currency === "XTR" ? minor.toLocaleString("ru-RU") + " XTR" : (minor / 100).toLocaleString("ru-RU", {
      minimumFractionDigits: 2, maximumFractionDigits: 2
    }) + " " + currency;
  const selected = useMemo(
    () => orders.find((item) => item.order_id === selectedId) || null,
    [orders, selectedId]
  );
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
        .every(reason => transfer.missing.includes(reason));
  };
  const reviewGrowth = async (orderId = null) => {
    const generation = ++reviewGeneration.current;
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
      return Array.isArray(rows) && rows.length === Math.min(total,20) &&
        result.overdue_lead_review_limited === (total > 20) &&
        new Set(rows.map(row => row.lead_id)).size === rows.length &&
        rows.every(row => typeof row.lead_id === "string" && row.lead_id &&
          ["new","contacted","qualified","offer_presented"].includes(row.stage) &&
          Object.hasOwn(result.overdue_followup_by_stage,row.stage) &&
          typeof row.channel === "string" && row.channel && Number.isSafeInteger(row.due_at_ms) &&
          row.due_at_ms >= 0 && row.due_at_ms <= result.observed_at_ms &&
          ["verified_first_party","legacy_origin_unbound","identity_conflict","lead_unavailable","message_unavailable","unavailable"].includes(row.origin_status) &&
          Array.isArray(row.product_refs_from_orders) && row.product_refs_from_orders.every(ref => ["program","offering"].includes(ref?.kind) && typeof ref.id === "string" && ref.id) &&
          row.review_only === true && row.outreach_authorized === false);
    };
    try {
      const result = await getJson(endpoint + (orderId ? "/orders/" + encodeURIComponent(orderId) + "/attribution" : "/funnel-metrics"), auth);
      if (generation !== reviewGeneration.current) return;
      if (orderId) {
        const row = result?.payload;
        if (result?.kind !== "attribution_result" || !exactScope(row) || row.chain?.conversion !== orderId ||
            !Array.isArray(row.missing_chain) || !Array.isArray(row.learning_blockers) || typeof row.verified !== "boolean" ||
            typeof row.learning_eligible !== "boolean" || typeof row.current_payment_eligible !== "boolean" ||
            !exactOriginAndMoney(row, orders.find(order => order.order_id === orderId))) throw Error("Несовпадение доказательств заказа");
        setGrowthReview({ orderId, attribution: row });
      } else {
        if (!exactScope(result) || !Number.isSafeInteger(result.lead_count) || !Number.isSafeInteger(result.order_count) ||
            !Number.isSafeInteger(result.externally_verified_order_count) || !Number.isSafeInteger(result.currently_eligible_order_count) ||
            !validAmounts(result.verified_gross_captured_minor_by_currency) || !validAmounts(result.current_eligible_minor_by_currency) ||
            !Number.isSafeInteger(result.legacy_payment_provenance_unknown_order_count) || !validAmounts(result.legacy_payment_provenance_unknown_minor_by_currency) || !validAmounts(result.current_legacy_eligible_minor_by_currency) ||
            !validAmounts(result.overdue_followup_by_stage) || !Array.isArray(result.priority_review_stages) || !validReview(result) || !validLeadReview(result) || !validLossReview(result) ||
            result.net_revenue_not_computed !== true || !qualificationValid(result.buyer_qualification) ||
            !qualificationProposalsValid(result.buyer_qualification, result.tenant_id, result.business_id)) throw Error("Сервер не подтвердил показатели");
        setGrowthReview({ orderId, metrics: result });
      }
    } catch (reason) {
      if (generation === reviewGeneration.current) setGrowthReview({ orderId, error: "Данные не подтверждены: " + (reason?.message || "ошибка сервера") });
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
    return "Статус счёта: " + (o.invoice_status || "неизвестен");
  };

  const showLeadContext = async (leadId) => {
    if (!loaded || busy) return;
    const generation = ++contextGeneration.current;
    if (leadId === focusedLead) {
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
    if (!loaded || busy || !apiKey || !liveLead || !quote ||
        !selectedProgram || existingOpenSale) return;
    const combination = [tenantId, businessId, liveLead.lead_id,
      liveLead.customer_id, selectedProgram, quote.offer_id].join(":");
    if (pendingRequest.current?.combination !== combination) {
      pendingRequest.current = { combination, key: crypto.randomUUID() };
    }
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const response = await postJson(endpoint + "/orders", {
        lead_id: liveLead.lead_id, customer_id: liveLead.customer_id,
        ...(quote.offering_id ? {offering_id: quote.offering_id, offer_fingerprint: quote.fingerprint} : {program_id: selectedProgram, offer_id: quote.offer_id}),
        idempotency_key: pendingRequest.current.key,
      }, auth);
      if (!receiptIsOrder(response) || response.amount_minor !== quote.amount_minor ||
          response.currency !== quote.currency || (quote.offering_id ? response.offering_id !== quote.offering_id || response.program_id !== null || response.paid_minor !== 0 : response.program_id !== selectedProgram) ||
          response.lead_id !== liveLead.lead_id ||
          response.customer_id !== liveLead.customer_id ||
          response.offer_id !== quote.offer_id) {
        throw new Error("Создание счёта не совпало с подтверждённым предложением");
      }
      const persisted = await getJson(endpoint + "/orders/" +
        encodeURIComponent(response.order_id), auth);
      if (!receiptIsOrder(persisted) || persisted.invoice_id !== response.invoice_id ||
          persisted.amount_minor !== response.amount_minor ||
          persisted.currency !== response.currency || (quote.offering_id && (persisted.offering_id !== quote.offering_id || persisted.program_id !== null || persisted.checkout_supported !== false || persisted.fulfilment_supported !== false))) {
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

  const enrollBuyer = async (order) => {
    if (busy || !order.program_id || !order.current_payment_eligible || !order.provider_verified) return;
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const enrollment = await postJson(apiBase.replace(/\/$/, "") + "/business-workspace/programs/" +
        encodeURIComponent(order.program_id) + "/enrollments", { customer_id: order.customer_id, order_id: order.order_id }, auth);
      if (enrollment.commercial_order_id !== order.order_id || enrollment.customer_id !== order.customer_id ||
          enrollment.program_id !== order.program_id) throw new Error();
      setNotice("Клиент зачислен. Уроки доступны по личной ссылке участника в разделе «Мои покупки и уроки».");
    } catch { setError("Зачисление по этому заказу не подтверждено. Проверьте оплату и действующие зачисления."); }
    finally { setBusy(false); }
  };

  const reconcilePayment = async (order) => {
    if (!apiKey || busy || !receiptIsOrder(order) ||
        (!checkoutLinks[order.order_id] && order.provider_verified !== true)) return;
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
          <div aria-label="Очередь проверки обращений">
            <h4>Просроченные действия владельца</h4>
            <small>Приоритет по наблюдаемому числу просрочек этапа, затем сроку. Это не прогноз покупки, не доказанная причина потери и не разрешение на сообщение.</small>
            {growthReview.metrics.overdue_lead_review_limited && <p>Показаны первые 20 обращений.</p>}
            {growthReview.metrics.overdue_lead_review.map(row => <article key={row.lead_id} className="timeline-row">
              <strong>{STAGE_TITLE[row.stage]} · {row.channel}</strong>
              <span>{row.origin_status === "verified_first_party" ? "Исходное обращение подтверждено" : "Исходное обращение не подтверждено"}; {row.product_refs_from_orders.length ? "Есть связанный заказ" : "Товар или услуга не установлены"}.</span>
              <button type="button" className="ghost" disabled={!leads.some(lead=>lead.lead_id===row.lead_id)}
                onClick={() => { if (focusedLead!==row.lead_id) void showLeadContext(row.lead_id); }}>Открыть обращение № {row.lead_id.slice(-8)}</button>
            </article>)}
          </div>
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
            <small>Два непересекающихся периода от 90 до 60 и от 60 до 30 дней назад. Считаем одну полную оплату с подтверждением платёжной системы, зафиксированным по связанному обращению в первые 30 дней; это не вероятность покупки конкретного клиента, не маржа и не оценка качества канала.</small>
            {!growthReview.metrics.buyer_qualification.proof_available ? <p>Платёжные доказательства недоступны; ориентир не рассчитывается.</p> : null}
            {growthReview.metrics.buyer_qualification.channels.map(row => <article className="timeline-row" key={row.channel}>
              <strong>{row.channel}</strong>
              <span>Ранний период: {row.older_captures} из {row.older_leads}; контрольный: {row.recent_captures} из {row.recent_leads}.</span>
              <span>{row.historical_capture_rate === null ? "Данных недостаточно или история неустойчива; оценки нет." : `Контрольный исторический ориентир: ${Math.round(row.historical_capture_rate * 100)}%.`}</span>
              {row.unverified_money_leads > 0 ? <small>Не подтверждено платёжной системой: {row.unverified_money_leads} обращений. Не считаем отказами.</small> : null}
            </article>)}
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
          <label>Товар, услуга или опубликованная платная программа
            <select value={selectedProgram} onChange={(event) => {
              setSelectedProgram(event.target.value);
              pendingRequest.current = null;
            }}>
              <option value="">Выберите предложение</option>
              {offerings.map(item => <option key={"offering:" + item.id} value={"offering:" + item.id}>{item.title}</option>)}
              {programs.map((program) => (
                <option key={program.id} value={program.id}>{program.title}</option>
              ))}
            </select>
          </label>
          <label>Предложение с проверенной серверной ценой
            <select value={selectedOffer} disabled={!selectedProgram || quoteBusy}
              onChange={(event) => {
                setSelectedOffer(event.target.value);
                pendingRequest.current = null;
              }}>
              <option value="">{quoteBusy ? "Получаем цены…" : "Выберите предложение"}</option>
              {offers.map((offer) => (
                <option key={offer.offer_id} value={offer.offer_id}>
                  {offer.offer_id} · {money(offer.amount_minor, offer.currency)}
                </option>
              ))}
            </select>
          </label>
          {quote ? <p>Цена в каталоге: <strong>{money(quote.amount_minor, quote.currency)}</strong></p> : null}
          {!leads.some((lead) => lead.lifecycle_status === "active") ?
            <p className="muted-text">Нет действующих обращений: сначала нужен настоящий входящий диалог.</p> : null}
          {!programs.length && !offerings.length ?
            <p className="muted-text">Нет предложений с подтверждённой стоимостью.</p> : null}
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
        <button type="button" className="ghost" onClick={() => void loadReport()}>Проверить атрибуцию и экономику</button>
        {report?.error ? <p role="alert">Отчёт недоступен: {report.error}</p> : report ? <>
          <p>Платёжная система подтвердила историческое получение средств по {report.externally_verified_order_count} заказам.
            Привязка этих оплат к рекламируемому продукту не доказана. Не считаем их прибыльными продажами.</p>
          <ul>{Object.entries(report.verified_gross_captured_minor_by_currency || {}).map(([currency, amount]) =>
            <li key={currency}>Исторически получено: {money(amount, currency)}</li>)}</ul>
          {report.legacy_payment_provenance_unknown_order_count > 0 ? <><p>Исторические оплаты без подтверждённого признака боевого кабинета не включены в подтверждённую сумму.</p>
            <ul>{Object.entries(report.legacy_payment_provenance_unknown_minor_by_currency || {}).map(([currency, amount]) =>
              <li key={currency}>Режим исторической оплаты не установлен: {money(amount, currency)}. Требуется сверка.</li>)}</ul></> : null}
          <p>Подтверждённая сумма возвратов и чистая выручка неизвестны.</p>
          <p>Внутренние записи владельца, все наблюдаемые события. Они не являются подтверждением платёжной системы или рекламной конверсией.</p>
          <label>Продукт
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
              <small> Клиент: {lead.customer_id} · Диалог: {lead.conversation_id}</small>
              {leadWork && lead.lifecycle_status === "active" && focusedLead === lead.lead_id ? (
                <LeadWorkControls lead={lead} work={leadWork} apiBase={apiBase} auth={auth} postJson={postJson} readbackBlocked={!loaded || busy}
                  onDone={() => { ++reviewGeneration.current; ++contextGeneration.current; setGrowthReview(null); setFocusedLead(""); setLeadContext(null); setLeadContextError(""); void refresh(); }} findFollowupApproval={findFollowupApproval} />
              ) : null}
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
              try {
                const report = await getJson(endpoint + "/reconciliation", auth);
                setReconciliation(Array.isArray(report?.drifts) ? report : null);
              } catch (reason) {
                setReconciliation({ error: reason.message || "ошибка сети", drifts: [] });
              }
            }}>Сверить счета с платёжной системой</button>
            {reconciliation ? (reconciliation.error ? <p role="alert">Сверка не выполнена: {reconciliation.error}</p>
              : reconciliation.clean ? <p role="status">Расхождений нет. Проверено счетов: {reconciliation.invoices_checked}.</p>
              : <ul role="status">{reconciliation.drifts.map((d, i) => <li key={d.drift_key + (d.invoice_id || i)}>{DRIFT_LABELS[d.drift_key] || d.drift_key}: {money(Math.abs(d.delta_minor), orders[0]?.currency || "RUB")}</li>)}</ul>) : null}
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
                  <p><strong>Счёт:</strong> {order.invoice_id}</p>
                  <p><strong>Предложение:</strong> {order.offering_title || order.offer_id}</p>
                  <p><strong>Учтено в Billing:</strong> {money(order.paid_minor, order.currency)}</p>
                  <div aria-label="Доказательства коммерческого результата">
                    <button type="button" className="ghost" disabled={busy || growthReview?.pending} onClick={() => void reviewGrowth(order.order_id)}>Проверить атрибуцию</button>
                    {growthReview?.orderId === order.order_id && growthReview.error ? <p role="alert">{growthReview.error}</p> : null}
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
                      <p>Расходы по этому обращению не подтверждены. Маржа и прибыль не рассчитаны.</p>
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
                  {order.program_id && order.provider_verified && order.current_payment_eligible && order.status === "active" &&
                    leads.some(l => l.lead_id === order.lead_id && l.channel === "event_registration") ?
                    <button className="primary" type="button" disabled={busy} onClick={() => enrollBuyer(order)}>
                      Открыть участнику уроки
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
