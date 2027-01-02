import { useEffect, useRef, useState } from "react";
import { validProgramEnrollment, validProgramEnrollmentList } from "./programEnrollmentReadback.js";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
const newLesson = () => ({ editor_id: crypto.randomUUID(), title: "", content_kind: "link", content_ref: "" });
const KINDS = [
  ["link", "Ссылка"], ["text", "Текстовый материал"], ["audio", "Аудио"],
  ["video", "Видео"], ["document", "Документ"], ["image", "Изображение"],
  ["task", "Задание"], ["mixed", "Смешанный материал"]
];

// P2-42: Программа -> Уроки -> Материалы урока (several videos/attachments per lesson). Default OFF:
// the server also refuses "materials" unless BAI_PROGRAM_LESSON_MATERIALS_ENABLED is on. No audio here.
const LESSON_MATERIALS = String(import.meta.env.VITE_BAI_PROGRAM_LESSON_MATERIALS || "").trim().toLowerCase() === "true";
const MATERIAL_KINDS = KINDS.filter(([kind]) => kind !== "audio");
const newMaterial = () => ({ editor_id: crypto.randomUUID(), title: "", content_kind: "video", content_ref: "" });
const canonicalTitle = (value) => value.trim().replace(/\s+/gu, " ");
const lessonPayload = (item) => {
  const base = { title: canonicalTitle(item.title), content_kind: item.content_kind, content_ref: item.content_ref.trim() };
  const materials = (item.materials || []).filter((row) => row.title.trim() || row.content_ref.trim())
    .map((row) => ({ title: canonicalTitle(row.title), content_kind: row.content_kind, content_ref: row.content_ref.trim() }));
  return LESSON_MATERIALS && materials.length ? { ...base, materials } : base;
};

// The server receipt must prove exact ordered content, not merely the number of lessons.
function matchesProgramContent(actual, expected) {
  return Array.isArray(actual) && actual.length === expected.length && expected.every((item, index) => {
    const row = actual[index];
    return row?.position === index + 1 && row.title === item.title &&
      row.content_kind === item.content_kind && row.content_ref === item.content_ref &&
      matchesProgramContent(row.materials ?? [], item.materials ?? []);
  });
}

// P2-43: learner -> lesson -> send -> check result; approval IDs stay server-side (default OFF).
const SIMPLE_LESSON_SEND = String(import.meta.env.VITE_BAI_SIMPLE_LESSON_SEND || "").trim().toLowerCase() === "true";
const lessonSendable = (lesson) => [lesson, ...(lesson.materials || [])].every(({ content_kind, content_ref }) => {
  if (content_kind === "text") return true;
  const ref = content_ref.trim();
  return /^https:\/\/[^/?#@\s\\]+(?:[/?#][^\s\\]*)?$/i.test(ref) && URL.canParse(ref) && new URL(ref).port !== "0";
});
function MaterialPreview({ item }) {
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const { content_kind: kind, content_ref: value } = item;
  const ref = value.trim();
  if (!ref || (kind !== "text" && !lessonSendable({ content_kind: kind, content_ref: ref }))) return null;
  const label = item.title.trim() || KINDS.find(([key]) => key === kind)?.[1];
  const player = ["audio", "video", "image"].includes(kind);
  const media = { src: ref, onError: () => setFailed(true), style: { maxWidth: "100%", maxHeight: "55vh" } };
  return <div className="lesson-preview" style={{ overflowWrap: "anywhere" }}>
    <button type="button" className="ghost small" aria-expanded={open}
      onClick={() => { setOpen(!open); setFailed(false); }}>
      {open ? "Закрыть просмотр" : "Предпросмотр"} · {label}
    </button>
    {open && (kind === "text" ? <p style={{ whiteSpace: "pre-wrap" }}>{ref}</p> : <>
      {player && !failed && (kind === "image" ? <img {...media} alt={label} referrerPolicy="no-referrer" />
        : kind === "video" ? <video {...media} aria-label={label} controls playsInline preload="metadata" />
        : <audio {...media} aria-label={label} controls preload="metadata" />)}
      {failed && <p role="status">Браузер не открыл материал. Проверьте ссылку и права доступа.</p>}
      <p><a href={ref} rel="noreferrer noopener" target="_blank">Открыть на сайте {new URL(ref).hostname} ↗</a></p>
    </>)}
  </div>;
}

const preview = (item) => <MaterialPreview key={JSON.stringify([item.content_kind, item.content_ref])} item={item} />;

const mediaHint = "Для отправки укажите текст или HTTPS-ссылку на каждый материал. Ученик получит ссылки. Внутренние идентификаторы останутся в каталоге.";
const RESULT_COPY = {
  provider_accepted: "Провайдер принял сообщение. Доставка адресату провайдером не подтверждена.",
  awaiting_owner_approval: "Ждёт вашего подтверждения в Центре действий.",
  awaiting_provider_evidence: "Отправка выполняется. Повторять нельзя — проверьте позже.",
  provider_not_confirmed: "Провайдер не подтвердил отправку. Результата доставки нет.",
  approval_not_granted: "Подтверждение не дано или отозвано. Отправки по этому действию не будет.",
  approval_lookup_unconfirmed: "В доступном архиве подтверждение не найдено. Это не доказывает, что отправки не было; проверьте Центр действий.",
  approval_lookup_ambiguous: "В архиве несколько действий. Выберите точное подтверждение в подробном режиме."
};

// P2-44: learners and progress from existing enrollments + provider outcomes only (default OFF).
const LEARNER_PROGRESS = String(import.meta.env.VITE_BAI_PROGRAM_LEARNER_PROGRESS || "").trim().toLowerCase() === "true";

export const PROVIDER_FOR_CHANNEL = Object.freeze({ telegram: "telegram_bot", vk: "vk_messaging", max: "max_messaging", email: "email_connector", whatsapp: "whatsapp_cloud", line: "line_messaging", viber: "viber_messaging", instagram: "instagram_messaging", messenger: "messenger_messaging" });

function ProgramEnrollmentForm({ program, url, apiKey, customers, customerListStatus, sendableProviders, suggestedApprovalIds, onPrepareLessonSend, onRefreshCustomers, getJson, postJson }) {
  const activeCustomers = (customerListStatus === "ready" ? customers || [] : []).filter((customer) =>
    customer?.customer_id && customer?.status === "active"
  );
  const [customerId, setCustomerId] = useState("");
  const [enrollments, setEnrollments] = useState([]);
  const [enrollmentsKnown, setEnrollmentsKnown] = useState(false);
  const [enrollmentAttempt, setEnrollmentAttempt] = useState(null);
  const [enrollmentNotice, setEnrollmentNotice] = useState("");
  const enrollmentLock = useRef(false), mounted = useRef(false), verifiedRows = useRef(null);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [busy, setBusy] = useState(false);
  const [deliveryChoice, setDeliveryChoice] = useState({});
  const [approvalIds, setApprovalIds] = useState({});
  const [providerOutcomes, setProviderOutcomes] = useState({});
  // P3-44: canonical "lesson completed" facts + the server-issued owner action (flag on the server, default OFF).
  const [completions, setCompletions] = useState({});
  const [completionAction, setCompletionAction] = useState(null);
  const [continuations, setContinuations] = useState({});
  const [progressRefresh, setProgressRefresh] = useState(0);
  const [readingProgress, setReadingProgress] = useState(true);
  const [reconcileStatus, setReconcileStatus] = useState({});
  const [preparedNotice, setPreparedNotice] = useState("");
  const [simple, setSimple] = useState({ enrollmentId: "", lessonPosition: "" });
  const [error, setError] = useState("");
  const endpoint = url + "/" + encodeURIComponent(program.id) + "/enrollments";
  const headers = { "X-API-Key": apiKey };

  const refreshProgress = (rows = null) => {
    verifiedRows.current = Array.isArray(rows) ? rows : null;
    setReadingProgress(true); setProviderOutcomes({}); setCompletions({}); setContinuations({});
    setProgressRefresh((value) => value + 1);
  };
  const progressKnown = (enrollment) => Object.hasOwn(providerOutcomes, enrollment.id);
  const applyProgress = (id, verified) => {
    if (!Array.isArray(verified?.outcomes)) throw new Error("Некорректные подтверждения провайдера.");
    setProviderOutcomes((current) => ({ ...current, [id]: verified.outcomes }));
    setCompletions((current) => ({ ...current, [id]: Array.isArray(verified.completions) ? verified.completions : [] }));
    setContinuations((current) => ({ ...current, [id]: verified.continuation || null }));
    setCompletionAction(verified.completion_action?.endpoint === "/actions/execute" ? verified.completion_action : null);
  };
  useEffect(() => {
    let active = true;
    setReadingProgress(true);
    setProviderOutcomes({}); setCompletions({}); setContinuations({}); setCompletionAction(null);
    setEnrollmentsKnown(false); setError("");
    if (!apiKey) { setReadingProgress(false); return; }
    const confirmedRows = verifiedRows.current;
    verifiedRows.current = null;
    const read = confirmedRows === null ? getJson(endpoint, headers) : Promise.resolve({enrollments: confirmedRows});
    read.then(async (result) => {
      if (!active) return;
      if (!Array.isArray(result?.enrollments)) throw new Error("Некорректный список зачислений.");
      setEnrollments(result.enrollments); setEnrollmentsKnown(true);
      // Each learner's evidence must be read successfully before enabling a new
      // lesson draft. A failed lookup cannot masquerade as an empty history.
      await Promise.all(result.enrollments.map(async (enrollment) => {
        try {
          const verified = await getJson(endpoint + "/" + encodeURIComponent(enrollment.id) + "/provider-outcomes", headers);
          if (active) applyProgress(enrollment.id, verified);
        } catch {
          if (active) setError("Не удалось прочитать прогресс некоторых учеников. Обновите прогресс перед отправкой.");
        }
      }));
    }).catch((reason) => {
      if (active) setError("Не удалось прочитать зачисления: " + (reason.message || "ошибка сети"));
    }).finally(() => { if (active) setReadingProgress(false); });
    return () => { active = false; };
  }, [apiKey, endpoint, getJson, progressRefresh]);

  const validEnrollment = (row, customer) => validProgramEnrollment(row, program, customer);
  const alreadyEnrolled = id => enrollments.some(row => row.customer_id === id);

  const readEnrollment = async attempt => {
    // Canonical list readback is authoritative even when the enrollment POST
    // committed but its response was lost. Never create a second command here.
    try {
      const result = await getJson(endpoint, headers);
      if (!mounted.current) return;
      const rows = result?.enrollments;
      if (!validProgramEnrollmentList(rows, program)) throw Error("enrollment_readback_invalid");
      const confirmed = rows.find(row => row.customer_id === attempt.customerId);
      if (attempt.receiptId && confirmed?.id !== attempt.receiptId) throw Error("enrollment_receipt_unconfirmed");
      setEnrollments(rows); setEnrollmentsKnown(true); setEnrollmentAttempt(null);
      if (confirmed) {
        setCustomerId("");
        setEnrollmentNotice("Зачисление подтверждено по списку учеников. Материалы не отправлялись этой командой.");
      } else {
        setEnrollmentNotice("Подтверждённого зачисления пока нет. Можно проверить снова или повторить по вашему решению.");
      }
      refreshProgress(rows);
    } catch {
      if (mounted.current) {
        setEnrollmentsKnown(false); setEnrollmentAttempt(attempt);
        setError("Зачисление не удалось сверить. Сначала проверьте список без повторной записи.");
      }
    }
  };

  const enroll = async (event) => {
    event.preventDefault();
    if (program.access_mode === "paid" || busy || enrollmentLock.current || enrollmentAttempt || !enrollmentsKnown || !apiKey || !customerId.trim() ||
        alreadyEnrolled(customerId) || !activeCustomers.some((customer) => customer.customer_id === customerId)) return;
    enrollmentLock.current = true;
    setBusy(true); setError(""); setEnrollmentNotice("");
    const attempt = { customerId: customerId.trim(), receiptId: null };
    try {
      try {
        const receipt = await postJson(endpoint, { customer_id: attempt.customerId }, headers);
        if (validEnrollment(receipt, attempt.customerId)) attempt.receiptId = receipt.id;
      } catch { /* The write may have committed; canonical readback below. */ }
      if (mounted.current) await readEnrollment(attempt);
    } finally { enrollmentLock.current = false; if (mounted.current) setBusy(false); }
  };
  const recheckEnrollment = async () => {
    if (!enrollmentAttempt || busy || enrollmentLock.current) return;
    enrollmentLock.current = true; setBusy(true); setError(""); setEnrollmentNotice("");
    try { await readEnrollment(enrollmentAttempt); }
    finally { enrollmentLock.current = false; if (mounted.current) setBusy(false); }
  };

  const routesFor = (customerId) => {
    const customer = activeCustomers.find((item) => item.customer_id === customerId);
    return (customer?.identities || [])
      .filter((identity) => identity.status === "active" &&
        Boolean(identity.external_subject) &&
        sendableProviders.includes(PROVIDER_FOR_CHANNEL[identity.channel]))
      .map((identity) => identity.channel)
      .filter((channel, index, all) => all.indexOf(channel) === index);
  };

  // The canonical program action identity is one per enrollment/lesson.
  // Switching the messenger must not make an unresolved previous action
  // look like a new lesson. Only a terminal denial permits a new review.
  const lessonUnresolved = (enrollment, lesson) => {
    const prefix = enrollment.id + ":" + lesson.position + ":";
    const pending = new Set(["awaiting_owner_approval", "awaiting_provider_evidence",
      "provider_not_confirmed", "approval_lookup_ambiguous"]);
    return Object.entries(reconcileStatus).some(([key, status]) => key.startsWith(prefix) && pending.has(status))
      || Object.entries(suggestedApprovalIds).some(([key, id]) => key.startsWith(prefix) && id
        && reconcileStatus[key] !== "approval_not_granted" && reconcileStatus[key] !== "provider_accepted");
  };

  const prepareLesson = async (enrollment, lesson, channel) => {
    if (busy || !channel || !onPrepareLessonSend || !progressKnown(enrollment) || lessonUnresolved(enrollment, lesson)) return;
    setBusy(true);
    setError("");
    setPreparedNotice("");
    try {
      await onPrepareLessonSend({
        programId: program.id, enrollmentId: enrollment.id,
        lessonPosition: lesson.position, channel,
      });
      setPreparedNotice("Урок подготовлен в Центре действий. Отправки и подтверждения доставки пока нет.");
    } catch (reason) {
      setError("Не удалось подготовить урок: " + (reason.message || "ошибка сети"));
      setProviderOutcomes((current) => { const next = { ...current }; delete next[enrollment.id]; return next; });
    } finally {
      setBusy(false);
    }
  };

  const markCompleted = async (enrollment, lesson) => {
    if (!completionAction || busy || !progressKnown(enrollment)) return;
    setBusy(true);
    setError("");
    try {
      const key = "lesson-complete-" + enrollment.id + "-" + lesson.position;
      const outcome = await postJson(url.replace(/\/business-workspace\/programs\/?$/, "") + completionAction.endpoint, {
        action_type: completionAction.action_type,
        payload: { tenant_id: completionAction.tenant_id, user_id: completionAction.actor_id, business_id: completionAction.business_id,
          channel: "web", op: completionAction.op,
          arg: JSON.stringify({ program_id: program.id, enrollment_id: enrollment.id, lesson_position: lesson.position }) }
      }, { ...headers, "X-Idempotency-Key": key, "X-Action-ID": key });
      if (String(outcome?.status || "").toLowerCase() !== "verified") throw new Error(outcome?.reason || "отказ");
      const verified = await getJson(endpoint + "/" + encodeURIComponent(enrollment.id) + "/provider-outcomes", headers);
      applyProgress(enrollment.id, verified);
    } catch (reason) {
      setError("Не удалось подтвердить актуальное прохождение: " + (reason.message || "ошибка сети"));
      setProviderOutcomes((current) => { const next = { ...current }; delete next[enrollment.id]; return next; });
    } finally {
      setBusy(false);
    }
  };

  const reconcileLesson = async (enrollment, lesson, channel, approvalId) => {
    if (!channel || busy || !apiKey) return;
    setBusy(true);
    setError("");
    const key = enrollment.id + ":" + lesson.position + ":" + channel;
    try {
      const result = await postJson(
        endpoint + "/" + encodeURIComponent(enrollment.id) +
        "/lessons/" + encodeURIComponent(lesson.position) + "/reconcile",
        { channel, ...(approvalId?.trim() ? { approval_id: approvalId.trim() } : {}) }, headers,
      );
      if (!["provider_accepted", "awaiting_owner_approval", "awaiting_provider_evidence",
            "provider_not_confirmed", "approval_not_granted", "approval_lookup_unconfirmed", "approval_lookup_ambiguous"].includes(result?.status)) {
        throw new Error("Неизвестный ответ сверки с провайдером.");
      }
      setReconcileStatus((current) => ({ ...current, [key]: result.status }));
      if (result.status === "provider_accepted") {
        const verified = await getJson(endpoint + "/" + encodeURIComponent(enrollment.id) +
          "/provider-outcomes", headers);
        applyProgress(enrollment.id, verified);
      }
    } catch (reason) {
      setError("Не удалось подтвердить отправку: " + (reason.message || "ошибка сети"));
      setProviderOutcomes((current) => { const next = { ...current }; delete next[enrollment.id]; return next; });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      {program.access_mode === "paid" ? (
        <p className="muted-text">Ручное зачисление закрыто. Перед подготовкой урока для зачисленного ученика сервер повторно проверяет право доступа.</p>
      ) : <form onSubmit={enroll}>
        <label>Выберите существующего клиента
          <select value={customerId} disabled={busy || Boolean(enrollmentAttempt) || customerListStatus !== "ready"}
            onChange={(event) => setCustomerId(event.target.value)}>
            <option value="">Выберите клиента из вашего бизнеса</option>
            {activeCustomers.map((customer) => (
              <option key={customer.customer_id} value={customer.customer_id} disabled={alreadyEnrolled(customer.customer_id)}>
                {customer.display_name || customer.identities?.[0]?.display_name ||
                  customer.identities?.[0]?.username || customer.customer_id}{alreadyEnrolled(customer.customer_id) ? " · зачислен" : ""}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="ghost" disabled={busy || !apiKey || customerListStatus === "loading"}
          onClick={onRefreshCustomers}>Обновить список клиентов</button>
        {customerListStatus !== "ready" ? <p role="status">{customerListStatus === "error" ? "Список клиентов не подтверждён." : "Запрашиваем список клиентов…"}</p> : !activeCustomers.length ? (
          <p className="muted-text">Активных клиентов пока нет. Они появятся после входящих событий
            из подключённых каналов; вымышленных клиентов не создаём.</p>
        ) : null}
        <button type="submit" className="ghost" disabled={busy || !apiKey || !enrollmentsKnown || Boolean(enrollmentAttempt) || alreadyEnrolled(customerId) ||
          !activeCustomers.some((customer) => customer.customer_id === customerId)}>
          {busy ? "Зачисляем…" : "Зачислить без отправки материалов"}
        </button>
      </form>}
      {error ? <p role="alert">{error}</p> : null}
      {enrollmentNotice ? <p role="status">{enrollmentNotice}</p> : null}
      {enrollmentAttempt ? <button type="button" className="ghost" disabled={busy} onClick={recheckEnrollment}>Проверить зачисление</button> : null}
      {preparedNotice ? <p role="status" aria-label={"Подготовка материала · " + program.title}>{preparedNotice}</p> : null}
      <button type="button" className="ghost" disabled={busy || readingProgress || !apiKey || Boolean(enrollmentAttempt)} onClick={refreshProgress}>Обновить прогресс учеников</button>
      {readingProgress ? <p role="status" aria-label={"Проверка прогресса учеников · " + program.title}>Проверяем актуальный прогресс…</p> : null}
      {enrollments.map((enrollment) => {
        const next = progressKnown(enrollment) ? continuations[enrollment.id] : null;
        if (!next) return null;
        const name = activeCustomers.find((item) => item.customer_id === enrollment.customer_id)?.display_name || enrollment.customer_id;
        const lesson = program.lessons.find((item) => item.position === next.lesson_position);
        const channel = lesson && (routesFor(enrollment.customer_id).includes(deliveryChoice[enrollment.id + ":" + lesson.position])
          ? deliveryChoice[enrollment.id + ":" + lesson.position] : routesFor(enrollment.customer_id)[0]);
        return <div key={enrollment.id} className="recovery-box" aria-label={"Следующий шаг · " + name}>
          <strong>{name} · следующий шаг</strong>
          {next.state === "completed" ? <p>Программа завершена.</p> : next.state === "awaiting_completion" && lesson ? <p>Урок {lesson.position} принят провайдером; ждём подтверждения прохождения.</p>
            : next.state === "requires_owner_review" && lesson ? <><p>Урок {lesson.position}: {lesson.title}. Отправка материала не подтверждена.</p>
              <button type="button" className="primary small" disabled={busy || !channel || !lessonSendable(lesson) || lessonUnresolved(enrollment, lesson)} onClick={() => prepareLesson(enrollment, lesson, channel)}>Подготовить следующий урок</button>
              {!channel ? <small>Подключите подтверждённый канал клиента.</small> : null}</> : <p>Прогресс противоречив. Обновите сведения перед отправкой.</p>}
        </div>;
      })}
      <p className="muted-text">{enrollmentsKnown ? `Зачислено: ${enrollments.length}.` : "Список зачислений пока не подтверждён."} Для отправки урока используйте Центр действий:
        подготовка не означает согласие владельца, принятие провайдером или доставку клиенту.</p>
      {LEARNER_PROGRESS && enrollments.length ? (
        <table className="learner-progress" aria-label="Ученики и прогресс">
          <caption>Ученики и прогресс</caption>
          <thead><tr><th>Ученик</th><th>Зачислен</th>{program.lessons.map((lesson) => <th key={lesson.position} title={lesson.title}>Урок {lesson.position}</th>)}<th>Отправлено</th></tr></thead>
          <tbody>{enrollments.map((enrollment) => {
            const outcomes = providerOutcomes[enrollment.id] || [];
            const accepted = new Set(outcomes.filter((item) => item.status === "provider_accepted").map((item) => item.lesson_position));
            const completed = new Set((completions[enrollment.id] || []).filter((item) => item.status === "completed").map((item) => item.lesson_position));
            const name = activeCustomers.find((customer) => customer.customer_id === enrollment.customer_id)?.display_name || enrollment.customer_id;
            return <tr key={enrollment.id}>
              <td>{name}</td>
              <td>{enrollment.enrolled_at_ms ? new Date(Number(enrollment.enrolled_at_ms)).toLocaleDateString("ru-RU") : "—"}</td>
              {program.lessons.map((lesson) => <td key={lesson.position}>{!progressKnown(enrollment) ? "Не проверено" : completed.has(lesson.position) ? "✓ пройден"
                : accepted.has(lesson.position) ? <>✓ принято провайдером{completionAction ? <button type="button" className="ghost small" disabled={busy || !progressKnown(enrollment)}
                  onClick={() => markCompleted(enrollment, lesson)}>Отметить пройденным</button> : null}</> : "—"}</td>)}
              <td>{progressKnown(enrollment) ? `${accepted.size} из ${program.lessons.length}${completionAction ? ` · пройдено ${completed.size}` : ""}` : "Прогресс не проверен"}</td>
            </tr>;
          })}</tbody>
        </table>
      ) : null}
      {LEARNER_PROGRESS && enrollments.length ? <p className="muted-text">«Принято провайдером» — подтверждённая отправка. {completionAction ? "«Пройден» — каноническое событие прохождения, записанное по вашему решению через Центр действий." : "Доставка адресату и прохождение урока не подтверждаются: канонического события о прохождении нет, поэтому оно не показывается."}</p> : null}
      {SIMPLE_LESSON_SEND && enrollments.length ? (() => {
        const enrollment = enrollments.find((item) => item.id === simple.enrollmentId) || enrollments[0];
        const lesson = program.lessons.find((item) => item.position === Number(simple.lessonPosition)) || program.lessons[0];
        const channels = routesFor(enrollment.customer_id);
        const key = enrollment.id + ":" + lesson.position;
        const channel = channels.includes(deliveryChoice[key]) ? deliveryChoice[key] : (channels[0] || "");
        const approvalKey = key + ":" + channel;
        const approvalId = String(Object.prototype.hasOwnProperty.call(approvalIds, approvalKey) ? approvalIds[approvalKey] : (suggestedApprovalIds[approvalKey] || "")).trim();
        const proven = (providerOutcomes[enrollment.id] || []).some((item) => item.lesson_position === lesson.position && item.status === "provider_accepted");
        const nameOf = (item) => activeCustomers.find((customer) => customer.customer_id === item.customer_id)?.display_name || item.customer_id;
        return (
          <div className="simple-lesson-send recovery-box" aria-label="Отправка урока">
            <ol className="simple-steps">
              <li><label>1. Ученик<select value={enrollment.id} disabled={busy} onChange={(event) => setSimple((current) => ({ ...current, enrollmentId: event.target.value }))}>{enrollments.map((item) => <option key={item.id} value={item.id}>{nameOf(item)}</option>)}</select></label></li>
              <li><label>2. Урок<select value={lesson.position} disabled={busy} onChange={(event) => setSimple((current) => ({ ...current, lessonPosition: event.target.value }))}>{program.lessons.map((item) => <option key={item.position} value={item.position}>{item.position}. {item.title}</option>)}</select></label>
                {channels.length > 1 ? <label>Канал<select value={channel} disabled={busy} onChange={(event) => setDeliveryChoice((current) => ({ ...current, [key]: event.target.value }))}>{channels.map((item) => <option key={item} value={item}>{item}</option>)}</select></label> : null}</li>
              <li><button type="button" className="primary small" disabled={busy || !apiKey || !progressKnown(enrollment) || proven || !channel || !lessonSendable(lesson) || lessonUnresolved(enrollment, lesson)} onClick={() => prepareLesson(enrollment, lesson, channel)}>3. Отправить на подтверждение</button>
                {!lessonSendable(lesson) ? <small>{mediaHint}</small> : !channel ? <small>У ученика нет подключённого канала с подтверждением владельца.</small> : null}</li>
              <li><button type="button" className="ghost small" disabled={busy || !apiKey || !channel || proven} onClick={() => reconcileLesson(enrollment, lesson, channel, approvalId)}>4. Проверить результат</button>
                <span role="status">{!progressKnown(enrollment) ? "Прогресс не проверен; обновите сведения." : proven ? RESULT_COPY.provider_accepted : reconcileStatus[approvalKey] ? RESULT_COPY[reconcileStatus[approvalKey]] : approvalId ? "Можно проверить результат." : "Проверка восстановит подтверждение из архива, если оно имеется."}</span></li>
            </ol>
            <small>Подтверждение владельца, проверка получателя и сверка с провайдером выполняются сервером как раньше.</small>
          </div>
        );
      })() : null}
      {SIMPLE_LESSON_SEND && enrollments.length ? <details className="technical-inline"><summary>Подробный режим (технические идентификаторы)</summary>{renderDetailed()}</details> : renderDetailed()}
    </div>
  );

  function renderDetailed() {
    return enrollments.map((enrollment) => {
        const channels = routesFor(enrollment.customer_id);
        const label = activeCustomers.find((customer) =>
          customer.customer_id === enrollment.customer_id)?.display_name || enrollment.customer_id;
        return (
          <div key={enrollment.id} className="recovery-box">
            <strong>Зачислен: {label}</strong>
            {!channels.length ? <p>Нет активной идентичности в подключённом канале с подтверждением владельца.</p> : null}
            {program.lessons.map((lesson) => {
              const key = enrollment.id + ":" + lesson.position;
              const channel = channels.includes(deliveryChoice[key]) ? deliveryChoice[key] : (channels[0] || "");
              const approvalKey = key + ":" + channel;
              const supported = lessonSendable(lesson);
              const proven = (providerOutcomes[enrollment.id] || []).find((item) =>
                item.lesson_position === lesson.position && item.status === "provider_accepted"
              );
              return (
                <div key={key}>
                  <p>Урок {lesson.position}: {lesson.title} · {!progressKnown(enrollment) ? "Прогресс не проверен" : proven
                    ? "Провайдер принял сообщение; доставка адресату не доказана"
                    : "Подтверждённой отправки ещё нет"}</p>
                  {supported && channels.length && !proven ? (
                    <>
                      <label>Канал урока {lesson.position}
                        <select value={channel} disabled={busy}
                          onChange={(event) => setDeliveryChoice((current) => ({ ...current, [key]: event.target.value }))}>
                          {channels.map((item) => <option key={item} value={item}>{item}</option>)}
                        </select>
                      </label>
                      <button className="ghost" type="button" disabled={busy || !apiKey || !progressKnown(enrollment) || lessonUnresolved(enrollment, lesson)}
                        onClick={() => prepareLesson(enrollment, lesson, channel)}>
                        Подготовить урок {lesson.position} к отправке
                      </button>
                      <label>ID подтверждённого действия для урока {lesson.position} (необязательно)
                        <input type="text" autoComplete="off" value={Object.prototype.hasOwnProperty.call(approvalIds, approvalKey)
                          ? approvalIds[approvalKey] : (suggestedApprovalIds[approvalKey] || "")}
                          disabled={busy}
                          onChange={(event) => setApprovalIds((current) => ({
                            ...current, [approvalKey]: event.target.value,
                          }))} />
                      </label>
                      <button className="ghost" type="button" disabled={busy || !apiKey || !channel}
                        onClick={() => reconcileLesson(enrollment, lesson, channel,
                          Object.prototype.hasOwnProperty.call(approvalIds, approvalKey)
                            ? approvalIds[approvalKey] : (suggestedApprovalIds[approvalKey] || ""))}>
                        Проверить подтверждение у провайдера
                      </button>
                      {reconcileStatus[approvalKey] === "awaiting_owner_approval" ? <p>Ожидается подтверждение владельца.</p> : null}
                      {reconcileStatus[approvalKey] === "approval_not_granted" ? <p role="alert">Подтверждение не предоставлено или отозвано. Отправка по этому действию запрещена.</p> : null}
                      {reconcileStatus[approvalKey] === "awaiting_provider_evidence" ? <p>Выполнение ожидается; повторять отправку нельзя.</p> : null}
                      {reconcileStatus[approvalKey] === "provider_not_confirmed" ? <p>Отправка не подтверждена провайдером; результата доставки нет.</p> : null}
                      {["approval_lookup_unconfirmed", "approval_lookup_ambiguous"].includes(reconcileStatus[approvalKey]) ? <p role="status">{RESULT_COPY[reconcileStatus[approvalKey]]}</p> : null}
                    </>
                  ) : !supported ? <p>{mediaHint}</p> : null}
                </div>
              );
            })}
          </div>
        );
      });
  }
}

/** Phase 18: atomic course publication; actual lesson delivery is not enabled. */
export function ProgramPublicationWorkspace(props) {
  // Credential replacement, business switching and origin changes must dispose
  // the entire private catalog/editor rather than retain old owner state.
  const scope = JSON.stringify([props.apiBase, props.tenantId, props.businessId, props.apiKey]);
  const incarnation = useRef({ scope, generation: 0 });
  if (incarnation.current.scope !== scope) {
    incarnation.current = { scope, generation: incarnation.current.generation + 1 };
  }
  return <ScopedProgramPublicationWorkspace key={incarnation.current.generation} {...props} />;
}

function ScopedProgramPublicationWorkspace({ apiBase, apiKey, tenantId, businessId, getJson, initialGetJson = getJson, postJson, customers = [], customerListStatus = "idle", sendableProviders = [], suggestedApprovalIds = {}, onPrepareLessonSend, onRefreshCustomers }) {
  const [programs, setPrograms] = useState([]);
  const [drafts, setDrafts] = useState([]);
  const [editingDraft, setEditingDraft] = useState(null);
  const [title, setTitle] = useState("");
  const [accessMode, setAccessMode] = useState("free");
  const [lessons, setLessons] = useState([newLesson()]);
  const [busy, setBusy] = useState("");
  const [unresolved, setUnresolved] = useState(null);
  const editorLocked = Boolean(busy || unresolved);
  const mutationUncertain = reason => ![400,401,403,404,409,422].includes(Number(reason?.httpStatus));
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const pending = useRef(null);
  const draftPending = useRef(null);
  // Invalidate catalog reads that started before a confirmed mutation or a newer read.
  const catalogGeneration = useRef({ programs: 0, drafts: 0 });
  const [catalogReads, setCatalogReads] = useState({ programs: "idle", drafts: "idle" });
  const [catalogErrors, setCatalogErrors] = useState({ programs: "", drafts: "" });
  const catalogMounted = useRef(false);
  const catalogDenied = useRef(false);
  const [authorityDenied, setAuthorityDenied] = useState(false);
  const url = apiBase.replace(/\/$/, "") + "/business-workspace/programs";
  const draftUrl = apiBase.replace(/\/$/, "") + "/business-workspace/program-drafts";
  const headers = apiKey ? { "X-API-Key": apiKey } : {};

  // The published catalog and drafts are separate projections of the same
  // canonical owner. Publish each confirmed read as it settles; a slow or
  // failed draft request must not suppress already verified lesson access.
  const readCatalog = async (kind, read, stillActive = () => true) => {
    const generation = ++catalogGeneration.current[kind];
    const current = () => catalogMounted.current && !catalogDenied.current && stillActive() && generation === catalogGeneration.current[kind];
    const target = kind === "programs" ? url : draftUrl;
    const setRows = kind === "programs" ? setPrograms : setDrafts;
    setCatalogReads(previous => ({ ...previous, [kind]: "loading" }));
    setCatalogErrors(previous => ({ ...previous, [kind]: "" }));
    try {
      const result = await read(target, headers);
      if (!current()) return;
      const rows = result?.[kind];
      if (!Array.isArray(rows) || rows.some(row => !row || row.tenant_id !== tenantId ||
          row.business_id !== businessId || !Array.isArray(row.lessons))) {
        throw new Error("Некорректный список текущего бизнеса.");
      }
      setRows(rows);
      setCatalogReads(previous => ({ ...previous, [kind]: "ready" }));
    } catch (reason) {
      if (!current()) return;
      if ([401, 403].includes(reason?.httpStatus)) {
        // Both views use the same signed owner scope. A definitive authority
        // denial invalidates both, including an independently pending response.
        catalogDenied.current = true;
        setAuthorityDenied(true);
        ++catalogGeneration.current.programs;
        ++catalogGeneration.current.drafts;
        setPrograms([]);
        setDrafts([]);
        setCatalogReads({ programs: "error", drafts: "error" });
        setCatalogErrors({ programs: "Доступ к программам текущего бизнеса не подтверждён.", drafts: "" });
        setEditingDraft(null);
        setTitle("");
        setLessons([newLesson()]);
        pending.current = null;
        draftPending.current = null;
        setUnresolved(null);
        setNotice("");
        return;
      }
      setRows([]);
      setCatalogReads(previous => ({ ...previous, [kind]: "error" }));
      setCatalogErrors(previous => ({ ...previous, [kind]:
        (kind === "programs" ? "Не удалось загрузить программы: " : "Не удалось загрузить черновики: ") + (reason.message || "ошибка сети") }));
    }
  };
  const invalidateCatalog = (kind) => {
    ++catalogGeneration.current[kind];
    // If a confirmed write overtakes the initial read, retain the receipt but
    // do not present the resulting partial list as a complete snapshot.
    setCatalogReads(previous => previous[kind] !== "ready" ? { ...previous, [kind]: "partial" } : previous);
    setCatalogErrors(previous => ({ ...previous, [kind]: "" }));
  };
  useEffect(() => {
    let active = true;
    catalogMounted.current = true;
    if (apiKey) {
      void readCatalog("programs", initialGetJson, () => active);
      void readCatalog("drafts", getJson, () => active);
    }
    return () => { active = false; catalogMounted.current = false; };
  }, [url, draftUrl, apiKey, getJson, initialGetJson, tenantId, businessId]);

  const changeLesson = (index, field, value) => {
    if (editorLocked) return;
    pending.current = null;
    draftPending.current = null;
    setLessons((current) => current.map((item, position) => (
      position === index ? { ...item, [field]: value } : item
    )));
  };

  const changeMaterial = (lessonIndex, materialIndex, field, value) => {
    if (editorLocked) return;
    pending.current = null;
    draftPending.current = null;
    const newRow = field === "add" ? newMaterial() : null;
    setLessons((current) => current.map((item, position) => {
      if (position !== lessonIndex) return item;
      const materials = [...(item.materials || [])];
      if (field === "add") { if (materials.length < 10) materials.push(newRow); }
      else if (field === "move") {
        const to = materialIndex + value;
        if (to >= 0 && to < materials.length) materials.splice(to, 0, ...materials.splice(materialIndex, 1));
      }
      else if (field === null) materials.splice(materialIndex, 1);
      else materials[materialIndex] = { ...materials[materialIndex], [field]: value };
      return { ...item, materials };
    }));
  };

  // An existing draft has an exact canonical identifier. If the command
  // response is lost, read its next revision rather than repeating a write.
  // New programs have no known ID and retain their existing same-key retry.
  const draftTransition = async (draft, body, expected) => {
    const matches = (row) => row?.tenant_id === tenantId && row.business_id === businessId &&
      row.id === draft.id && row.revision === draft.revision + 1 && row.status === expected.status &&
      row.title === expected.title && (row.access_mode ?? "free") === expected.accessMode &&
      matchesProgramContent(row.lessons, expected.lessons);
    try {
      const received = await postJson(draftUrl + "/" + encodeURIComponent(draft.id), body, headers);
      if (!matches(received)) throw new Error("Сервер не подтвердил точную версию черновика.");
      return received;
    } catch (reason) {
      const status = Number(reason?.httpStatus || 0);
      if (!catalogMounted.current || catalogDenied.current || (status >= 400 && status < 500)) throw reason;
      const current = await getJson(url + "/" + encodeURIComponent(draft.id), headers);
      if (!matches(current)) throw reason;
      return current;
    }
  };

  const publish = async (event) => {
    event.preventDefault();
    if (busy || catalogDenied.current || unresolved && unresolved.kind !== "publish") return;
    if (!apiKey || !title.trim() || lessons.some((item) => (
      !item.title.trim() || !item.content_ref.trim()
    ))) {
      setError("Для публикации необходимо подключение к бизнесу, название программы и заполненные уроки.");
      return;
    }
    const payload = {
      title: canonicalTitle(title),
      lessons: lessons.map(lessonPayload),
      ...(!editingDraft ? { access_mode: accessMode } : {}),
    };
    const signature = JSON.stringify(payload);
    if (editingDraft && editingDraft.signature !== signature) {
      setError("Сначала сохраните изменения черновика, затем публикуйте его.");
      return;
    }
    if (!pending.current || pending.current.signature !== (signature + ":" + (editingDraft?.id || "new"))) {
      pending.current = { signature: signature + ":" + (editingDraft?.id || "new"), key: "program-" + crypto.randomUUID() };
    }
    setBusy("publish");
    setError("");
    setNotice("");
    try {
      const published = editingDraft
        ? await draftTransition(editingDraft, {
          action: "publish", expected_revision: editingDraft.revision,
          idempotency_key: pending.current.key,
        }, { ...payload, accessMode, status: "active" })
        : await postJson(url, {
          ...payload, idempotency_key: pending.current.key,
        }, headers);
      if (!catalogMounted.current || catalogDenied.current) return;
      if (!published || published.tenant_id !== tenantId ||
          published.business_id !== businessId || published.status !== "active" || (published.access_mode ?? "free") !== accessMode ||
          published.title !== payload.title || !matchesProgramContent(published.lessons, payload.lessons) ||
          (editingDraft && (published.id !== editingDraft.id || published.revision !== editingDraft.revision + 1)) || !published.id) {
        throw new Error("Сервер не подтвердил публикацию; повтор сохранит номер операции.");
      }
      invalidateCatalog("programs");
      if (editingDraft) invalidateCatalog("drafts");
      pending.current = null;
      draftPending.current = null;
      setUnresolved(null);
      setEditingDraft(null);
      setDrafts((existing) => existing.filter((item) => item.id !== published.id));
      setPrograms((existing) => [published, ...existing.filter((item) => item.id !== published.id)]);
      setTitle("");
      setAccessMode("free");
      setLessons([newLesson()]);
      setNotice("Программа сохранена и опубликована в каталоге " + PUBLIC_BRAND + ". Номер: " + published.id);
      // The validated publication receipt is authoritative. Refresh is an explicit
      // catalog action; do not keep the editor locked or overwrite newer drafts
      // with a second, potentially stale read after successful publication.
    } catch (reason) {
      if (catalogMounted.current && !catalogDenied.current && mutationUncertain(reason)) setUnresolved({kind:"publish"});
      setError("Публикация не подтверждена: " + (reason.message || "ошибка сети") +
        ". Повтор прежней операции использует тот же ключ.");
    } finally {
      setBusy("");
    }
  };

  const clearEditor = () => {
    setUnresolved(null);
    setEditingDraft(null);
    setTitle("");
    setAccessMode("free");
    setLessons([newLesson()]);
    pending.current = null;
    draftPending.current = null;
    setError("");
    setNotice("");
  };

  const resetEditor = () => {
    if (editorLocked) return;
    clearEditor();
  };

  const continueDraft = (draft) => {
    if (editorLocked || !draft || draft.status !== "draft") return;
    if (!LESSON_MATERIALS && draft.lessons.some((item) => item.materials?.length)) {
      setError("В этом черновике есть вложения. Включите редактор материалов, чтобы сохранить их при изменении уроков.");
      return;
    }
    const restoredLessons = (draft.lessons || []).map((item) => ({
      editor_id: crypto.randomUUID(), title: item.title, content_kind: item.content_kind, content_ref: item.content_ref,
      materials: (item.materials || []).map((row) => ({ editor_id: crypto.randomUUID(), title: row.title, content_kind: row.content_kind, content_ref: row.content_ref })),
    }));
    const normalized = { title: draft.title, lessons: restoredLessons.map(lessonPayload) };
    setTitle(draft.title);
    setAccessMode(draft.access_mode ?? "free");
    setLessons(restoredLessons.length ? restoredLessons : [newLesson()]);
    setEditingDraft({ id: draft.id, revision: draft.revision, signature: JSON.stringify(normalized) });
    pending.current = null;
    draftPending.current = null;
    setError("");
    setNotice("Черновик открыт. Изменения сохраняются только по кнопке «Сохранить черновик».");
  };

  const saveDraft = async () => {
    if (!apiKey || busy || catalogDenied.current || unresolved && unresolved.kind !== "save-draft" || !title.trim()) return;
    const raw = lessons.map(lessonPayload);
    const selected = raw.filter((item) => item.title || item.content_ref || item.materials?.length);
    if (selected.some((item) => !item.title || !item.content_ref)) {
      setError("Укажите и название, и материал каждого добавленного урока.");
      return;
    }
    const payload = { title: canonicalTitle(title), lessons: selected };
    const signature = JSON.stringify(payload);
    const requestSignature = (editingDraft?.id || "new") + ":" + accessMode + ":" + signature;
    if (!draftPending.current || draftPending.current.signature !== requestSignature) {
      draftPending.current = {
        signature: requestSignature, key: "program-draft-" + crypto.randomUUID()
      };
    }
    setBusy("save-draft");
    setError("");
    setNotice("");
    try {
      const saved = editingDraft
        ? await draftTransition(editingDraft, {
          action: "save", expected_revision: editingDraft.revision,
          ...payload, idempotency_key: draftPending.current.key,
        }, { ...payload, accessMode, status: "draft" })
        : await postJson(draftUrl, {
          ...payload, access_mode: accessMode, idempotency_key: draftPending.current.key,
        }, headers);
      if (!catalogMounted.current || catalogDenied.current) return;
      if (saved?.tenant_id !== tenantId || saved?.business_id !== businessId ||
          saved?.status !== "draft" || (saved.access_mode ?? "free") !== accessMode || saved?.title !== payload.title ||
          !matchesProgramContent(saved?.lessons, payload.lessons) ||
          saved.revision !== (editingDraft ? editingDraft.revision + 1 : 1) ||
          (editingDraft && saved.id !== editingDraft.id) || !saved.id) {
        throw new Error("Сервер не подтвердил сохранение черновика.");
      }
      invalidateCatalog("drafts");
      const refreshedSignature = JSON.stringify(payload);
      setEditingDraft({ id: saved.id, revision: saved.revision, signature: refreshedSignature });
      setDrafts((existing) => [saved, ...existing.filter((item) => item.id !== saved.id)]);
      draftPending.current = null;
      pending.current = null;
      setUnresolved(null);
      setNotice("Черновик сохранён в " + PUBLIC_BRAND + ". Его можно открыть позже. Номер: " + saved.id);
    } catch (reason) {
      if (catalogMounted.current && !catalogDenied.current && mutationUncertain(reason)) setUnresolved({kind:"save-draft"});
      setError("Черновик не подтверждён: " + (reason.message || "ошибка сети") +
        ". При повторе используется тот же ключ операции.");
    } finally {
      setBusy("");
    }
  };

  const archiveDraft = async (draft) => {
    if (!apiKey || busy || catalogDenied.current || draft.status !== "draft" ||
        unresolved && (unresolved.kind !== "archive" || unresolved.draft.id !== draft.id || unresolved.draft.revision !== draft.revision)) return;
    const signature = "archive:" + draft.id + ":" + draft.revision;
    if (!draftPending.current || draftPending.current.signature !== signature) {
      draftPending.current = { signature, key: "program-draft-" + crypto.randomUUID() };
    }
    setBusy("archive");
    setError("");
    try {
      const archived = await draftTransition(draft, {
        action: "archive", expected_revision: draft.revision,
        idempotency_key: draftPending.current.key,
      }, { title: draft.title, lessons: draft.lessons, accessMode: draft.access_mode ?? "free", status: "archived" });
      if (!catalogMounted.current || catalogDenied.current) return;
      if (archived?.id !== draft.id || archived?.status !== "archived") {
        throw new Error("Архивирование не подтверждено сервером.");
      }
      invalidateCatalog("drafts");
      draftPending.current = null;
      setUnresolved(null);
      setDrafts((existing) => existing.filter((item) => item.id !== archived.id));
      // A server-acknowledged archive must close the editor even while this
      // request owns the busy flag; a user-initiated reset stays blocked.
      if (editingDraft?.id === archived.id) clearEditor();
      setNotice("Черновик архивирован. Опубликованные программы не затронуты.");
    } catch (reason) {
      if (catalogMounted.current && !catalogDenied.current && mutationUncertain(reason)) setUnresolved({kind:"archive",draft});
      setError("Не удалось архивировать черновик: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  const refresh = async () => {
    if (busy || !apiKey) return;
    catalogDenied.current = false;
    setAuthorityDenied(false);
    setBusy("refresh");
    setError("");
    // Keep the existing refresh busy boundary until both requests settle,
    // without delaying publication of the independently verified result.
    try {
      await Promise.all([readCatalog("programs", getJson), readCatalog("drafts", getJson)]);
    } finally {
      if (catalogMounted.current) setBusy("");
    }
  };

  return (
    <section className="panel" aria-labelledby="business-programs-title">
      <div className="panel-title-row">
        <div><p className="eyebrow">Материалы и программы</p>
          <h2 id="business-programs-title">Программы обучения</h2></div>
        <button type="button" className="ghost" onClick={refresh}
          disabled={!apiKey || Boolean(busy)}>Обновить каталог</button>
      </div>
      <p className="muted-text">Создайте программу с уроками. Публикация сохраняет программу в вашем бизнесе,
        но пока не отправляет материалы клиентам и не создаёт платёж.</p>
      <p className="muted-text">Не помещайте пароли, токены и персональные данные в ссылки или ссылки на материалы.</p>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : null}
      {notice ? <p role="status" aria-label="Результат работы с программой">{notice}</p> : null}
      {unresolved ? <section className="recovery-box" aria-label="Неподтверждённая операция программы">
        <p>Результат операции неизвестен. Сначала повторите ту же операцию; новые изменения заблокированы. Обновление каталога только читает данные.</p>
        {unresolved.kind === "archive" ? <button type="button" className="ghost" disabled={Boolean(busy)||authorityDenied} onClick={()=>archiveDraft(unresolved.draft)}>Повторить архивирование</button> : null}
        <button type="button" className="ghost" disabled={Boolean(busy)} onClick={()=>{
          if(window.confirm("Операция могла уже завершиться. Отказ от повтора не отменяет её на сервере. Закрыть редактор и обновить каталог?")){clearEditor();void refresh();}
        }}>Отказаться от повтора</button>
      </section> : null}
      <div className="navigation-row">
        <button type="button" className="ghost" disabled={editorLocked} onClick={resetEditor}>Новая программа</button>
      </div>
      {editingDraft ? <p role="status">Редактируется черновик {editingDraft.id} · Версия: {editingDraft.revision}</p> : null}
      <form onSubmit={publish}>
        <label>Название программы
          <input type="text" maxLength={200} value={title}
            disabled={editorLocked}
            onChange={(event) => { if(editorLocked)return;setTitle(event.target.value); pending.current = null; draftPending.current = null; }}
            placeholder="Например: Четыре шага к результату" />
        </label>
        <label>Режим доступа
          <select value={accessMode}
            disabled={editorLocked || Boolean(editingDraft)}
            onChange={(event) => { if(editorLocked)return;setAccessMode(event.target.value); pending.current = null; }}>
            <option value="free">Бесплатная программа</option>
            <option value="paid">Платная программа — только подтверждённое право доступа</option>
          </select>
        </label>
        {accessMode === "paid" ? (
          <p className="muted-text">Публикация платной программы сама не назначает цену
            и не подтверждает оплату. Пока PSP и право доступа не проверены,
            зачисление и выдача закрыты.</p>
        ) : null}
        <h3>Уроки ({lessons.length} из 100)</h3>
        {lessons.map((item, index) => (
          <fieldset key={item.editor_id} disabled={editorLocked}>
            <legend>Урок {index + 1}</legend>
            <label>Название урока
              <input type="text" maxLength={200} value={item.title}
                onChange={(event) => changeLesson(index, "title", event.target.value)} />
            </label>
            <label>Тип материала
              <select value={item.content_kind}
                onChange={(event) => changeLesson(index, "content_kind", event.target.value)}>
                {KINDS.map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}
              </select>
            </label>
            <label>Ссылка HTTPS или идентификатор сохранённого материала
              <input type="text" maxLength={2048} value={item.content_ref}
                onChange={(event) => changeLesson(index, "content_ref", event.target.value)} />
            </label>
            {preview(item)}
            {item.content_ref.trim() && !lessonSendable(item) ? <small>{mediaHint}</small> : null}
            {LESSON_MATERIALS ? <div className="lesson-materials">
              <h4>Материалы урока ({(item.materials || []).length} из 10)</h4>
              {(item.materials || []).map((material, materialIndex) => (
                <div className="lesson-material-row" key={material.editor_id}>
                  <label>Название<input type="text" maxLength={200} value={material.title} onChange={(event) => changeMaterial(index, materialIndex, "title", event.target.value)} /></label>
                  <label>Тип<select value={material.content_kind} onChange={(event) => changeMaterial(index, materialIndex, "content_kind", event.target.value)}>{MATERIAL_KINDS.map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}</select></label>
                  <label>Ссылка HTTPS или идентификатор<input type="text" maxLength={2048} value={material.content_ref} onChange={(event) => changeMaterial(index, materialIndex, "content_ref", event.target.value)} /></label>
                  {preview(material)}
                  {[-1, 1].map((step) => <button key={step} type="button" className="ghost small"
                    disabled={materialIndex + step < 0 || materialIndex + step >= item.materials.length}
                    onClick={() => changeMaterial(index, materialIndex, "move", step)}>
                    {step < 0 ? "Материал выше" : "Материал ниже"}
                  </button>)}
                  <button type="button" className="ghost small" onClick={() => changeMaterial(index, materialIndex, null)}>Убрать материал</button>
                </div>
              ))}
              {(item.materials || []).length < 10 ? <button type="button" className="ghost small" onClick={() => changeMaterial(index, -1, "add")}>Добавить видео или вложение</button> : null}
            </div> : null}
            {lessons.length > 1 ? <div className="navigation-row">
              {[-1, 1, 0].map((step) => <button key={step} type="button" className="ghost"
                disabled={index + step < 0 || index + step >= lessons.length}
                onClick={() => {
                  if(editorLocked)return;
                  if (!step && !window.confirm("Удалить урок «" + (item.title || index + 1) + "» со всеми материалами?")) return;
                  pending.current = null;
                  draftPending.current = null;
                  setLessons((current) => {
                    const next = [...current];
                    const [lesson] = next.splice(index, 1);
                    if (step) next.splice(index + step, 0, lesson);
                    return next;
                  });
                }}>{step ? (step < 0 ? "Урок выше" : "Урок ниже") : "Удалить урок " + (index + 1)}</button>)}
            </div> : null}
          </fieldset>
        ))}
        {lessons.length < 100 ? (
          <button type="button" className="ghost" disabled={editorLocked} onClick={() => {
            if(editorLocked)return;
            pending.current = null;
            draftPending.current = null;
            const lesson = newLesson();
            setLessons((current) => current.length < 100 ? [...current, lesson] : current);
          }}>Добавить урок</button>
        ) : null}
        <button type="button" className="ghost" onClick={saveDraft}
          disabled={!apiKey || authorityDenied || Boolean(busy) || Boolean(unresolved && unresolved.kind !== "save-draft") || !title.trim()}>
          {busy === "save-draft" ? "Сохраняем черновик…" : "Сохранить черновик"}
        </button>
        <button type="button" className="primary" onClick={publish}
          disabled={!apiKey || authorityDenied || Boolean(busy) || Boolean(unresolved && unresolved.kind !== "publish") || !title.trim() ||
            lessons.some((item) => !item.title.trim() || !item.content_ref.trim())}>
          {busy === "publish" ? "Сохраняем…" : editingDraft ? "Опубликовать черновик" : "Опубликовать программу"}
        </button>
      </form>
      <h3>Сохранённые черновики</h3>
      {catalogErrors.drafts ? <p role="alert">{catalogErrors.drafts}</p> : null}
      {catalogReads.drafts === "loading" ? <p role="status">Проверяем черновики…</p> : null}
      {catalogReads.drafts === "partial" ? <p role="status">Черновик сохранён. Полный каталог ещё не подтверждён; обновите его.</p> : null}
      {drafts.length ? (
        <ul>{drafts.map((draft) => (
          <li key={draft.id}>
            <strong>{draft.title}</strong>
            <p>Уроков: {draft.lessons.length} · Версия: {draft.revision} · {draft.access_mode === "paid" ? "Платная" : "Бесплатная"}</p>
            <div className="navigation-row">
              <button type="button" className="ghost" disabled={editorLocked}
                onClick={() => continueDraft(draft)}>Продолжить черновик</button>
              <button type="button" className="ghost" disabled={editorLocked}
                onClick={() => archiveDraft(draft)}>Архивировать черновик</button>
            </div>
          </li>
        ))}</ul>
      ) : catalogReads.drafts === "ready" ? <p className="muted-text">Черновиков пока нет.</p> : null}
      <h3>Опубликованные программы</h3>
      {catalogErrors.programs ? <p role="alert">{catalogErrors.programs}</p> : null}
      {catalogReads.programs === "loading" ? <p role="status">Проверяем опубликованные программы…</p> : null}
      {catalogReads.programs === "partial" ? <p role="status">Публикация подтверждена. Полный каталог ещё не подтверждён; обновите его.</p> : null}
      {programs.length ? (
        <ul>{programs.map((item) => (
          <li key={item.id}>
            <strong>{item.title}</strong>
            <p>Уроков: {item.lessons.length} · Статус: {item.status}
              · Доступ: {item.access_mode === "paid" ? "платный" : "бесплатный"}</p>
            <small>{item.id}</small>
            <ol>{item.lessons.map((lesson) => (
              <li key={lesson.position}>{lesson.title} · {lesson.content_kind}{preview(lesson)}
                {lesson.materials?.length ? <ul className="lesson-material-list">{lesson.materials.map((material) => <li key={material.position}>{material.title} · {material.content_kind}{preview(material)}</li>)}</ul> : null}</li>
            ))}</ol>
            <ProgramEnrollmentForm key={item.id} program={item} url={url}
              apiKey={apiKey} customers={customers} customerListStatus={customerListStatus} sendableProviders={sendableProviders}
              suggestedApprovalIds={suggestedApprovalIds} onPrepareLessonSend={onPrepareLessonSend} onRefreshCustomers={onRefreshCustomers}
              getJson={getJson} postJson={postJson} />
          </li>
        ))}</ul>
      ) : catalogReads.programs === "ready" ? <p className="muted-text">Программ пока нет.</p> : null}
    </section>
  );
}
