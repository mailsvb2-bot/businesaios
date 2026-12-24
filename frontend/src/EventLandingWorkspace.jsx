import { useRef, useState } from "react";
import { EventLandingPreview } from "./PublicEventLanding.jsx";
import "./EventLandingWorkspace.css";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
const START_CONTENT = {
  eyebrow: "Онлайн-мероприятие",
  hero_title: "",
  hero_subtitle: "",
  audience_title: "Для кого",
  audience_points: "",
  outcomes_title: "Что вы узнаете",
  outcome_points: "",
  agenda_title: "Программа",
  agenda_points: "",
  speaker_title: "Организатор",
  speaker_text: "",
  faq_title: "Частые вопросы",
  faq: [],
  cta_title: "Участие в мероприятии",
  cta_text: "",
  theme: "calm"
};

const EDITOR_FIELDS = [
  ["eyebrow", "Надзаголовок", 120, false],
  ["hero_title", "Название мероприятия", 180, true],
  ["hero_subtitle", "Описание", 800, false],
  ["audience_title", "Заголовок: для кого", 120, true],
  ["audience_points", "Кому полезно (один пункт на строку, максимум 6)", 280, false],
  ["outcomes_title", "Заголовок: результаты", 120, true],
  ["outcome_points", "Ожидаемые результаты (по одному на строку, максимум 6)", 280, false],
  ["agenda_title", "Заголовок: программа", 120, true],
  ["agenda_points", "Программа (один пункт на строку, максимум 6)", 280, false],
  ["speaker_title", "Заголовок: организатор", 120, true],
  ["speaker_text", "Об организаторе", 1200, false],
  ["faq_title", "Заголовок: вопросы", 120, true],
  ["cta_title", "Заголовок: участие", 180, true],
  ["cta_text", "Как получить доступ или записаться", 600, false]
];
const MULTILINE = new Set(["hero_subtitle", "audience_points", "outcome_points", "agenda_points", "speaker_text", "cta_text"]);

function asEditor(content) {
  const value = content || START_CONTENT;
  return {
    ...START_CONTENT,
    ...value,
    audience_points: (value.audience_points || "").constructor === Array ? value.audience_points.join("\n") : String(value.audience_points || ""),
    outcome_points: (value.outcome_points || "").constructor === Array ? value.outcome_points.join("\n") : String(value.outcome_points || ""),
    agenda_points: (value.agenda_points || "").constructor === Array ? value.agenda_points.join("\n") : String(value.agenda_points || ""),
    faq: Array.isArray(value.faq) ? value.faq.map((item) => ({ question: item.question || "", answer: item.answer || "" })) : []
  };
}

function toPayload(editor) {
  const list = (text) => String(text || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
  const content = {
    ...editor,
    audience_points: list(editor.audience_points),
    outcome_points: list(editor.outcome_points),
    agenda_points: list(editor.agenda_points),
    faq: editor.faq.filter((item) => item.question.trim() || item.answer.trim())
  };
  for (const key of ["audience_points", "outcome_points", "agenda_points"]) {
    if (content[key].length > 6) throw new Error("В каждом списке допускается не более 6 пунктов.");
  }
  if (content.faq.length > 6 || content.faq.some((item) => !item.question.trim() || !item.answer.trim())) {
    throw new Error("Заполните вопрос и ответ для каждого пункта FAQ (не более 6).");
  }
  return content;
}

function publicLink(tenantId, businessId, eventId) {
  const url = new URL(window.location.origin + window.location.pathname);
  url.searchParams.set("event_tenant", tenantId);
  url.searchParams.set("event_business", businessId);
  url.searchParams.set("event_id", eventId);
  return url.toString();
}

// P2-45: registrations linked to inquiries, payment, reminders and attendance (default OFF).
const REGISTRATION_LINKS_ENABLED = import.meta.env.VITE_BAI_EVENT_REGISTRATION_LINKS === "true";
const REMINDER_REASONS = { contact_not_stored: "Недоступны: контакт не хранится", consent_revoked: "Согласие отозвано, контакт удалён", retention_expired: "Срок хранения истёк, контакт удалён" };
const ATTENDANCE_LABELS = { attended: "Пришёл", no_show: "Не пришёл", unknown: "Не отмечено" };

function validateCommercialResults(result, tenantId, businessId, eventId) {
  const fail = () => { throw new Error("Сервер не подтвердил происхождение или суммы."); };
  if (result.tenant_id !== tenantId || result.business_id !== businessId || result.event_id !== eventId ||
      result.costs_verified !== false || result.profit_minor !== null || result.consent_scope !== "registration_only" ||
      result.external_conversion_sent !== false || !Array.isArray(result.registrations)) fail();
  const ids = new Set(), orders = new Set();
  const gross = Object.create(null), eligible = Object.create(null);
  for (const row of result.registrations) {
    if (typeof row.registration_id !== "string" || ids.has(row.registration_id) || !Array.isArray(row.orders) ||
        !["not_confirmed", "verified_event_registration"].includes(row.origin_status) ||
        (row.origin_status === "not_confirmed" && row.orders.length)) fail();
    ids.add(row.registration_id);
    for (const order of row.orders) {
      if (typeof order.order_id !== "string" || orders.has(order.order_id) || !/^[A-Z]{3}$/.test(order.currency) ||
          [order.verified_capture_minor, order.current_eligible_minor].some(v => v !== null && (!Number.isSafeInteger(v) || v < 0)) ||
          (order.current_eligible_minor !== null && order.current_eligible_minor !== order.verified_capture_minor)) fail();
      orders.add(order.order_id);
      for (const [totals, value] of [[gross, order.verified_capture_minor], [eligible, order.current_eligible_minor]]) {
        if (value !== null) {
          totals[order.currency] = (totals[order.currency] || 0) + value;
          if (!Number.isSafeInteger(totals[order.currency])) fail();
        }
      }
    }
  }
  for (const [actual, confirmed] of [[gross, result.verified_capture_minor_by_currency], [eligible, result.current_eligible_minor_by_currency]]) {
    if (!confirmed || Object.keys(actual).length !== Object.keys(confirmed).length ||
        Object.keys(actual).some(currency => actual[currency] !== confirmed[currency])) fail();
  }
}

function evidenceAmounts(totals) {
  return Object.entries(totals).map(([currency, amount]) => currency === "XTR" ? amount + " XTR" : new Intl.NumberFormat("ru-RU", {style: "currency", currency}).format(amount / 10 ** new Intl.NumberFormat("ru-RU", {style: "currency", currency}).resolvedOptions().maximumFractionDigits)).join(", ") || "Нет подтверждённых сумм";
}

export function EventLandingWorkspace({ apiBase, tenantId, businessId, apiKey, getJson, postJson }) {
  const [eventId, setEventId] = useState("");
  const [snapshot, setSnapshot] = useState(null);
  const [editor, setEditor] = useState(() => asEditor());
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [registrationSummary, setRegistrationSummary] = useState(null);
  const [registrationLinks, setRegistrationLinks] = useState(null);
  const [commercialResults, setCommercialResults] = useState(null);
  const commercialGeneration = useRef(0);
  const [pages, setPages] = useState(null);
  const [webinars, setWebinars] = useState(null);
  const [webinar, setWebinar] = useState(false);
  const editorDialog = useRef(null);
  const editorLauncher = useRef(null);
  const pending = useRef(null);
  const writeInFlight = useRef(false);
  const currentId = eventId.trim();
  const loaded = Boolean(snapshot && snapshot.event_id === currentId);
  const published = loaded && snapshot.status === "published";
  const unavailable = loaded && snapshot.webinar_available === false;
  const canPublish = loaded && !unavailable && !dirty && (!published || snapshot.has_unpublished_changes);
  const endpoint = apiBase.replace(/\/$/, "") + "/business-workspace/event-landings/" + encodeURIComponent(currentId);
  const headers = apiKey ? { "X-API-Key": apiKey } : {};
  let previewContent = null;
  try { previewContent = toPayload(editor); } catch { /* Form errors are shown on save, never crash the owner UI. */ }

  const changeEventId = (value) => {
    if (writeInFlight.current) return;
    setEventId(value);
    setWebinar(false);
    setSnapshot(null);
    setRegistrationSummary(null);
    setRegistrationLinks(null);
    commercialGeneration.current += 1;
    setCommercialResults(null);
    setEditor(asEditor());
    setDirty(false);
    setError("");
    setNotice("");
    pending.current = null;
  };

  const changeContent = (field, value) => {
    if (writeInFlight.current) return;
    setEditor((old) => ({ ...old, [field]: value }));
    setDirty(true);
    setNotice("");
  };

  const loadPage = async (requestedId) => {
    if (!requestedId || !apiKey || busy) return;
    if (loaded && dirty && requestedId !== currentId) {
      setError("Сначала сохраните изменения текущего мероприятия перед переходом.");
      return;
    }
    commercialGeneration.current += 1;
    setCommercialResults(null);
    setBusy("load");
    setError("");
    setNotice("");
    try {
      const result = await getJson((apiBase.endsWith("/") ? apiBase.slice(0, -1) : apiBase) + "/business-workspace/event-landings/" + encodeURIComponent(requestedId), headers);
      if (result.event_id !== requestedId) throw new Error("Сервер вернул другое мероприятие.");
      setEventId(requestedId);
      setWebinar(result.webinar === true);
      setSnapshot(result);
      setRegistrationSummary(null);
      setRegistrationLinks(null);
      setEditor(asEditor(result.draft));
      setDirty(false);
      pending.current = null;
      setNotice("Черновик и статус публикации загружены из " + PUBLIC_BRAND + ".");
    } catch (reason) {
      if (reason.httpStatus === 404) {
        setSnapshot(null);
        setNotice("Для этого ID ещё нет страницы. Заполните форму и нажмите «Создать черновик».");
      } else {
        setError("Не удалось загрузить страницу: " + (reason.message || "ошибка сети"));
      }
    } finally {
      setBusy("");
    }
  };

  const refresh = () => loadPage(currentId);

  const loadPages = async () => {
    if (!apiKey || busy) return;
    setBusy("list");
    setError("");
    try {
      const result = await getJson((apiBase.endsWith("/") ? apiBase.slice(0, -1) : apiBase) + "/business-workspace/event-landings?include_webinars=true", headers);
      if (result.tenant_id !== tenantId || result.business_id !== businessId || !Array.isArray(result.items)) {
        throw new Error("Сервер не подтвердил список вашего бизнеса.");
      }
      setPages(result.items);
      const existing = new Set(result.items.map(item => item.event_id));
      setWebinars((result.webinars || []).filter(item => !existing.has(item.event_id)));
    } catch (reason) {
      setError("Не удалось получить список мероприятий: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  const commit = async (action) => {
    if (!apiKey || !currentId || busy || writeInFlight.current) return;
    if ((action === "create" && loaded) || (action !== "create" && !loaded)) return;
    if ((action === "publish" || action === "unpublish") && dirty) {
      setError("Сначала сохраните изменения черновика. Несохранённые поля нельзя публиковать.");
      return;
    }
    let payload;
    try {
      payload = {
        action,
        ...(action === "create" && webinar ? { webinar: true } : {}),
        ...(action === "create" || action === "save" ? { content: toPayload(editor), source: "manual" } : {}),
        ...(action === "create" ? {} : { expected_revision: snapshot.revision })
      };
    } catch (reason) {
      setError(reason.message);
      return;
    }
    // A retry after an ambiguous network failure must reuse exactly the same
    // idempotency key for the same action, revision and content.
    const signature = JSON.stringify([currentId, payload]);
    writeInFlight.current = true;
    setBusy(action);
    setError("");
    setNotice("");
    try {
      if (!pending.current || pending.current.signature !== signature) {
        // CSPRNG, including WebKit contexts without randomUUID; never leave
        // a rejected key generation outside the visible error boundary.
        const nonce = crypto.getRandomValues(new Uint8Array(16));
        pending.current = { signature, key: "landing-" + Array.from(nonce, (v) => v.toString(16).padStart(2, "0")).join("") };
      }
      const result = await postJson(endpoint, { ...payload, idempotency_key: pending.current.key }, headers);
      // An idempotent replay can return the current event after another
      // operator changed its status. Never tell the owner "published" when
      // the canonical publication receipt is no longer the requested one.
      if (result.event_id !== currentId ||
          (action === "create" && (result.status !== "draft" || result.revision !== 1)) ||
          (action === "save" && result.revision !== payload.expected_revision + 1) ||
          (action === "publish" && (result.status !== "published" || result.published_revision !== payload.expected_revision)) ||
          (action === "unpublish" && result.status !== "draft")) {
        setSnapshot(null);
        throw new Error("Статус изменился после запроса. Загрузите актуальную версию.");
      }
      setSnapshot(result);
      setRegistrationSummary(null);
      setRegistrationLinks(null);
      setEditor(asEditor(result.draft));
      setDirty(false);
      pending.current = null;
      const names = { create: "Черновик создан", save: "Черновик сохранён", publish: "Опубликовано", unpublish: "Снято с публикации" };
      setNotice(names[action] + ". Подтверждено сервером (ревизия " + result.revision + ").");
      setPages(null);
      setWebinars(null);
    } catch (reason) {
      if (reason.httpStatus === 409) {
        setError("Конфликт: страница уже существует или её изменили в другом сеансе. Загрузите актуальную версию перед повторным действием.");
      } else {
        setError("Сервер не подтвердил действие: " + (reason.message || "ошибка сети") + ". Повтор того же действия использует прежний ключ.");
      }
    } finally {
      writeInFlight.current = false;
      setBusy("");
    }
  };

  const loadRegistrations = async () => {
    if (!loaded || !apiKey || busy) return;
    setBusy("registration-summary");
    setError("");
    try {
      const result = await getJson(endpoint + "/registrations/summary?include_activity=true", headers);
      if (result.event_id !== currentId || !Number.isInteger(result.registrations)) {
        throw new Error("Неподтверждённая статистика.");
      }
      setRegistrationSummary(result);
      if (REGISTRATION_LINKS_ENABLED) {
        const links = await getJson(endpoint + "/registrations/links", headers);
        setRegistrationLinks(links.event_id === currentId && Array.isArray(links.registrations) ? links.registrations : null);
      }
    } catch (reason) {
      setError("Не удалось загрузить регистрации: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  const loadCommercialResults = async () => {
    if (!loaded || !apiKey || busy) return;
    const generation = ++commercialGeneration.current;
    setCommercialResults(null);
    setBusy("commercial-results");
    setError("");
    try {
      const result = await getJson(endpoint + "/commercial-results", headers);
      validateCommercialResults(result, tenantId, businessId, currentId);
      if (commercialGeneration.current === generation) setCommercialResults(result);
    } catch (reason) {
      if (commercialGeneration.current === generation) setError("Не удалось подтвердить коммерческий результат: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  const markAttendance = async (registrationId, outcome) => {
    if (!REGISTRATION_LINKS_ENABLED || !apiKey || busy) return;
    setBusy("attendance");
    setError("");
    try {
      await postJson(endpoint + "/registrations/" + encodeURIComponent(registrationId) + "/attendance",
        { outcome, idempotency_key: "attendance-" + registrationId + "-" + outcome }, headers);
      const links = await getJson(endpoint + "/registrations/links", headers);
      setRegistrationLinks(Array.isArray(links.registrations) ? links.registrations : null);
    } catch (reason) {
      setError("Не удалось отметить посещение: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  // P3-45: a reminder only for participants who explicitly consented; the send is an owner action through
  // /actions/execute -> approval -> executor (the page itself never sends).
  const prepareReminder = async (registrationId) => {
    if (!REGISTRATION_LINKS_ENABLED || !apiKey || busy) return;
    setBusy("reminder");
    setError("");
    try {
      const plan = await getJson(endpoint + "/registrations/" + encodeURIComponent(registrationId) + "/reminder-plan", headers);
      if (plan.action_type !== "send_message@v1" || plan.execution_allowed !== false || plan.next_boundary !== "/actions/execute") {
        throw new Error("Неподтверждённый план напоминания.");
      }
      const actionId = "event-reminder-" + currentId + "-" + registrationId.slice(-16);
      await postJson(apiBase.replace(/\/$/, "") + "/actions/execute", {
        action_type: "send_message@v1",
        payload: { business_id: businessId, provider_key: plan.provider_key, user_id: plan.recipient, text: plan.text,
          subject: plan.subject, channel: plan.channel, kind: "owner_manual" }
      }, { ...headers, "X-Idempotency-Key": actionId, "X-Action-ID": actionId });
      setNotice("Напоминание подготовлено и ждёт вашего подтверждения в разделе согласований.");
    } catch (reason) {
      setError("Не удалось подготовить напоминание: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  const revokeReminder = async (registrationId) => {
    if (!REGISTRATION_LINKS_ENABLED || !apiKey || busy) return;
    setBusy("reminder");
    try {
      await postJson(endpoint + "/registrations/" + encodeURIComponent(registrationId) + "/reminder-consent/revoke", {}, headers);
      const links = await getJson(endpoint + "/registrations/links", headers);
      setRegistrationLinks(Array.isArray(links.registrations) ? links.registrations : null);
    } catch (reason) {
      setError("Не удалось отозвать согласие: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  const adjustFaq = (index, key, value) => {
    if (writeInFlight.current) return;
    setEditor((old) => ({
      ...old,
      faq: old.faq.map((item, i) => i === index ? { ...item, [key]: value } : item)
    }));
    setDirty(true);
  };

  return (
    <section className="panel event-landing-launch" aria-labelledby="business-event-landing-title">
      <div className="panel-title-row">
        <div><p className="eyebrow">Мероприятия</p><h2 id="business-event-landing-title">Страница мероприятия</h2></div>
        <span className="privacy-badge">Страница для участников</span>
      </div>
      <p className="muted-text">Создавайте и публикуйте страницы мероприятий, управляйте заявками участников.</p>
      <button ref={editorLauncher} type="button" className="primary" aria-haspopup="dialog" disabled={!apiKey} onClick={() => editorDialog.current?.showModal()}>Открыть редактор</button>
      {!apiKey ? <p className="error-box">Сначала восстановите доступ владельца к кабинету.</p> : null}
      {dirty || pending.current ? <p role="status" className="muted-text">В редакторе осталось незавершённое действие.</p> : null}
      {/* A top-layer scroll surface isolates a write from unrelated workspace
          reads expanding above it, without waiting for any external provider. */}
      <dialog ref={editorDialog} className="panel event-landing-editor" aria-labelledby="event-landing-editor-title"
        onCancel={(event) => { if (busy || writeInFlight.current) event.preventDefault(); }}
        onClose={() => editorLauncher.current?.focus({ preventScroll: true })}>
      <div className="panel-title-row">
        <div><p className="eyebrow">Мероприятия</p><h2 id="event-landing-editor-title">Редактор страницы мероприятия</h2></div>
        <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => { if (!writeInFlight.current) editorDialog.current?.close(); }}>Закрыть редактор</button>
        <span className="privacy-badge">{webinar ? "Вебинар из бота" : "Страница для участников"}</span>
      </div>
      <p className="muted-text">Откройте мероприятие по его ID или создайте черновик. После сохранения можно опубликовать страницу, а затем снять её с публикации. Пока вы не нажали «Опубликовать», посетители не увидят черновик.</p>
      <div className="event-landing-id">
        <button type="button" className="ghost" disabled={!apiKey || Boolean(busy)} onClick={loadPages}>
          {busy === "list" ? "Загружаем мероприятия…" : "Мои мероприятия"}
        </button>
        <span className="muted-text">Здесь можно выбрать опубликованный в боте вебинар и подготовить для него страницу.</span>
      </div>
      {pages ? <div className="event-landing-notice">
        {pages.length ? pages.map((page) => (
          <button type="button" className="ghost" key={page.event_id}
            disabled={Boolean(busy) || (loaded && dirty)}
            onClick={() => loadPage(page.event_id)}>
            {page.title || page.event_id} · {page.status === "published" ? "опубликовано" : "черновик"}
          </button>
        )) : <p>Страниц мероприятий пока нет. Создайте первую ниже.</p>}
        {webinars?.length ? <>
          <h3>Вебинары без страницы</h3>
          {webinars.map(item => <button type="button" className="ghost" key={item.event_id} disabled={Boolean(busy) || dirty}
            onClick={() => {
              changeEventId(item.event_id);
              setWebinar(true);
              setEditor(asEditor(item.content));
              setDirty(true);
            }}>{item.content.hero_title} · {item.when} · {item.timezone}</button>)}
        </> : <p>Новые вебинары появятся здесь после публикации в боте через /event_create.</p>}
      </div> : null}
      {unavailable ? <p role="status" className="event-landing-notice">Вебинар больше не доступен в боте. Регистрация и вход закрыты. Вы можете снять страницу с публикации или проверить заявки.</p>
        : webinar ? <p className="event-landing-notice">Расписание, комната и предложение связаны с вебинаром в боте.
        На личной странице участник получит доступ к актуальным ссылкам. Отмена вебинара закроет доступ.</p> : null}
      <div className="event-landing-id">
        <label>Идентификатор мероприятия
          <input aria-label="ID мероприятия" maxLength={200} disabled={Boolean(busy) || webinar} value={eventId} onChange={(e) => changeEventId(e.target.value)} placeholder="Например, webinar-2026-10" />
        </label>
        {webinar ? <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => changeEventId("")}>Другая страница</button> : null}
        <button type="button" className="ghost" disabled={!apiKey || !currentId || Boolean(busy)} onClick={refresh}>{busy === "load" ? "Загружаем…" : "Загрузить"}</button>
      </div>
      {!apiKey ? <p className="error-box">Сначала восстановите доступ владельца к кабинету.</p> : null}
      {error ? <div role="alert" className="error-box inline-error">{error}</div> : null}
      {notice ? <p role="status" className="event-landing-notice">{notice}</p> : null}
      {loaded ? <p className="muted-text">Ревизия: {snapshot.revision} · Статус: {published ? "опубликована" : "черновик"}{dirty ? " · есть несохранённые изменения" : ""}</p> : null}
      <div className="event-landing-fields">
        {EDITOR_FIELDS.map(([key, label, maxLength, required]) => (
          <label key={key}>{label}{required ? " *" : ""}
            {MULTILINE.has(key)
              ? <textarea disabled={Boolean(busy)} value={editor[key]} rows={key === "speaker_text" ? 2 : 3} onChange={(e) => changeContent(key, e.target.value)} />
              : <input disabled={Boolean(busy)} value={editor[key]} maxLength={maxLength} required={required} onChange={(e) => changeContent(key, e.target.value)} />}
          </label>
        ))}
        <label>Внешний вид страницы
          <select disabled={Boolean(busy)} value={editor.theme} onChange={(e) => changeContent("theme", e.target.value)}>
            <option value="calm">Спокойный</option>
            <option value="bold">Выразительный</option>
            <option value="minimal">Минималистичный</option>
          </select>
        </label>
      </div>
      <h3>Вопросы посетителей</h3>
      {editor.faq.map((item, index) => (
        <div className="event-faq-editor" key={index}>
          <label>Вопрос <input disabled={Boolean(busy)} maxLength={220} value={item.question} onChange={(e) => adjustFaq(index, "question", e.target.value)} /></label>
          <label>Ответ <textarea disabled={Boolean(busy)} maxLength={700} rows={2} value={item.answer} onChange={(e) => adjustFaq(index, "answer", e.target.value)} /></label>
          <button className="ghost" type="button" disabled={Boolean(busy)} onClick={() => changeContent("faq", editor.faq.filter((_, i) => index !== i))}>Удалить</button>
        </div>
      ))}
      <div className="event-landing-actions">
        <button className="ghost" type="button" disabled={Boolean(busy) || editor.faq.length >= 6} onClick={() => changeContent("faq", [...editor.faq, { question: "", answer: "" }])}>Добавить вопрос</button>
        <button className="primary" type="button" disabled={!currentId || !apiKey || loaded || Boolean(busy)} onClick={() => commit("create")}>{busy === "create" ? "Создаём…" : "Создать черновик"}</button>
        <button className="primary" type="button" disabled={!loaded || !apiKey || Boolean(busy) || !dirty} onClick={() => commit("save")}>{busy === "save" ? "Сохраняем…" : "Сохранить изменения"}</button>
        <button className="primary" type="button" disabled={!canPublish || Boolean(busy)} onClick={() => commit("publish")}>{busy === "publish" ? "Публикуем…" : "Опубликовать"}</button>
        <button className="ghost" type="button" disabled={!published || dirty || Boolean(busy)} onClick={() => commit("unpublish")}>Снять с публикации</button>
      </div>
      {published && !unavailable ? <p className="event-landing-notice">Публичная ссылка: <a href={publicLink(tenantId, businessId, currentId)} target="_blank" rel="noopener noreferrer">{publicLink(tenantId, businessId, currentId)}</a></p> : null}
      {loaded ? <div className="event-landing-notice">
        <button type="button" className="ghost" onClick={loadRegistrations} disabled={!apiKey || Boolean(busy)}>
          {busy === "registration-summary" ? "Считаем…" : "Показать заявки участников"}
        </button>
        {REGISTRATION_LINKS_ENABLED && webinar ? <button type="button" className="ghost" onClick={loadCommercialResults} disabled={!apiKey || Boolean(busy)}>
          {busy === "commercial-results" ? "Проверяем…" : "Проверить коммерческий результат"}
        </button> : null}
        {commercialResults ? <section aria-label="Коммерческий результат мероприятия">
          <p>Подтверждённые ранее оплаты: <strong>{evidenceAmounts(commercialResults.verified_capture_minor_by_currency)}</strong></p>
          <p>Оплаты с действующим подтверждением: <strong>{evidenceAmounts(commercialResults.current_eligible_minor_by_currency)}</strong></p>
          <p>Расходы не подтверждены. Прибыль не рассчитана. Согласие только на регистрацию; конверсии рекламным системам не передавались.</p>
          <div className="event-registration-table"><table className="event-registration-links">
            <thead><tr><th>Заявка</th><th>Происхождение</th><th>Заказы</th></tr></thead>
            <tbody>{commercialResults.registrations.map(row => <tr key={row.registration_id}>
              <td>{row.registration_id.slice(-8)} · {row.registration_status === "cancelled" ? "Отменена" : row.registration_status === "registered" ? "Активна" : row.registration_status}<small>Согласие: {row.consent_version}</small></td>
              <td>{row.origin_status === "verified_event_registration" ? "Подтверждена регистрация мероприятия" : "Происхождение не подтверждено"}</td>
              <td>{row.orders.length ? row.orders.map(order => <p key={order.order_id}>№ {order.order_id.slice(-8)}: {order.verified_capture_minor === null ? "Оплата не подтверждена" : evidenceAmounts({[order.currency]: order.verified_capture_minor})}; {order.current_eligible_minor === null ? "Действующая оплата не подтверждена" : "Действующая оплата подтверждена"}</p>) : "Нет подтверждённых заказов"}</td>
            </tr>)}</tbody>
          </table></div>
        </section> : null}
        {registrationSummary ? <div role="status" className="event-attendance-summary">
          <span>Активных заявок <strong>{registrationSummary.registrations}</strong></span>
          <span>Запросили вход <strong>{registrationSummary.joins}</strong></span>
          <span>Запросили предложение <strong>{registrationSummary.offers}</strong></span>
          <span>Отменили <strong>{registrationSummary.cancelled}</strong></span>
          <small>Заявки с сайта. Запрос ссылки не подтверждает посещение или оплату.</small>
        </div> : null}
        {REGISTRATION_LINKS_ENABLED && registrationLinks?.length ? <div className="event-registration-table"><table className="event-registration-links">
          <thead><tr><th>Заявка</th><th>Обращение</th><th>Оплата</th><th>Напоминания</th><th>Посещение</th></tr></thead>
          <tbody>{registrationLinks.map((row) => <tr key={row.registration_id}>
            <td>{row.registration_id.slice(-8)}</td>
            <td>{row.inquiry.lead_id ? <>Создано обращение <small>№ {row.inquiry.lead_id.slice(-8)}</small></> : "Без обращения"}</td>
            <td>{({not_requested:"Не запрашивалась", paid:"Подтверждена", unconfirmed:"Не подтверждена"})[row.payment.status] || "Требует проверки"}</td>
            <td>{row.reminders.allowed ? <>Разрешены (согласие участника)
                {published && !unavailable ? <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => prepareReminder(row.registration_id)}>Подготовить напоминание</button> : null}
                <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => revokeReminder(row.registration_id)}>Удалить контакт</button>
              </> : (REMINDER_REASONS[row.reminders.reason] || "Недоступны: контакт не хранится")}</td>
            <td>{ATTENDANCE_LABELS[row.attendance.outcome] || row.attendance.outcome}
              {row.attendance.outcome === "unknown" ? <>
                <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => markAttendance(row.registration_id, "attended")}>Пришёл</button>
                <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => markAttendance(row.registration_id, "no_show")}>Не пришёл</button>
              </> : null}</td>
          </tr>)}</tbody>
        </table></div> : null}
      </div> : null}
      <details className="event-landing-preview" open={false}>
        <summary>Предпросмотр текущих полей (не публичная публикация)</summary>
        {previewContent ? <EventLandingPreview content={previewContent} /> : <p role="status">Заполните все пары FAQ и сократите списки до шести пунктов для предпросмотра.</p>}
      </details>
      <small className="muted-text">С опубликованной страницы можно оставить заявку. Доставка уведомлений и проведение платежей не подключаются автоматически.</small>
      </dialog>
    </section>
  );
}
