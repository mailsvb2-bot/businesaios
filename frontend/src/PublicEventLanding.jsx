import { useCallback, useEffect, useRef, useState } from "react";
import "./EventLandingWorkspace.css";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
function SafeList({ items }) {
  return Array.isArray(items) && items.length
    ? <ul>{items.map((item, index) => <li key={index}>{item}</li>)}</ul>
    : <p>Информация появится после уточнения организатором.</p>;
}

export function EventLandingPreview({ content, registered = false, schedule }) {
  if (!content) return null;
  const dates = schedule?.sessions || [];
  const generatedDate = /^(?:День \d+: )?\d{2}\.\d{2}\.\d{4} · \d{2}:\d{2}$/;
  return (
    <article className={"event-public-card theme-" + (content.theme || "calm")}>
      <header className="event-public-hero">
        <p className="eyebrow">{dates.length ? "Онлайн-мероприятие · " + dates[0].start : content.eyebrow}</p>
        <h1>{content.hero_title}</h1>
        {content.hero_subtitle && !(dates.length && generatedDate.test(content.hero_subtitle)) ? <p>{content.hero_subtitle}</p> : null}
      </header>
      <div className="event-public-grid">
        <section><h2>{content.audience_title}</h2><SafeList items={content.audience_points} /></section>
        <section><h2>{content.outcomes_title}</h2><SafeList items={content.outcome_points} /></section>
        <section>{dates.length ? <>
          <h2>Актуальное расписание · {schedule.timezone}</h2>
          <SafeList items={dates.map(s => s.start + (s.end ? " — " + s.end : ""))} />
        </> : null}
        {!(dates.length && content.agenda_points?.every(p => generatedDate.test(p))) ? <>
          <h2>{content.agenda_title}</h2><SafeList items={content.agenda_points} />
        </> : null}</section>
        <section><h2>{content.speaker_title}</h2><p>{content.speaker_text || "Будет указано организатором."}</p></section>
      </div>
      {Array.isArray(content.faq) && content.faq.length ? (
        <section className="event-public-faq"><h2>{content.faq_title}</h2>
          {content.faq.map((item, index) => <details key={index}><summary>{item.question}</summary><p>{item.answer}</p></details>)}
        </section>
      ) : null}
      {registered ? null : <footer className="event-public-cta"><h2>{content.cta_title}</h2><p>{content.cta_text}</p></footer>}
    </article>
  );
}

export function parsePublicEventQuery(search) {
  const params = new URLSearchParams(search);
  const eventId = params.get("event_id");
  const tenantId = params.get("event_tenant");
  const businessId = params.get("event_business");
  return eventId && tenantId && businessId ? { eventId, tenantId, businessId } : null;
}

async function participantRequest(endpoint, ticket, action, position, schedule_revision) {
  const response = await fetch(endpoint, {
    method: "POST", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ticket, action, position, schedule_revision })
  });
  if (!response.ok) throw new Error("Ссылка устарела или регистрация недоступна.");
  return response.json();
}

function Material({ item }) {
  const ref = item.content_ref;
  if (!ref) return <p>Материал выдаёт организатор.</p>;
  if (["text", "task"].includes(item.content_kind)) return <p style={{whiteSpace: "pre-wrap"}}>{ref}</p>;
  return /^https:\/\//i.test(ref) ? <a href={ref} target="_blank" rel="noopener noreferrer">Открыть материал</a> : null;
}

function Purchases({ endpoint, ticket }) {
  const [orders, setOrders] = useState(null);
  const [status, setStatus] = useState("");
  async function load() {
    setOrders(null);
    setStatus("Проверяем доступ…");
    try {
      const result = await participantRequest(endpoint, ticket, "purchases");
      setOrders(result.orders);
      setStatus(result.orders.length ? "" : "Для этой регистрации пока нет заказов.");
    } catch { setStatus("Не удалось проверить покупки. Попробуйте ещё раз."); }
  }
  useEffect(() => {
    const clear = () => { if (document.hidden) setOrders(null); };
    document.addEventListener("visibilitychange", clear);
    return () => document.removeEventListener("visibilitychange", clear);
  }, []);
  return <section className="event-ticket-actions">
    <button type="button" className="ghost" disabled={status === "Проверяем доступ…"} onClick={load}>
      {orders ? "Обновить покупки" : "Мои покупки и уроки"}
    </button>
    {status && <span role="status">{status}</span>}
    {orders?.map((order, i) => <section key={i} style={{width: "100%"}}>
      <h3>{order.title} · {order.amount_minor / (order.currency === "XTR" ? 1 : 100)} {order.currency}</h3>
      {order.checkout_url ? <a href={order.checkout_url} target="_blank" rel="noopener noreferrer">Оплатить заказ</a>
        : <p>{{pending:"Ждём подтверждения оплаты.", paid:"Оплата подтверждена. Организатор ещё не открыл уроки.",
          available:"Доступ открыт", unavailable:"Доступ к заказу закрыт или требует проверки."}[order.status]}</p>}
      {order.lessons?.map(lesson => <details key={lesson.position}>
        <summary>{lesson.position}. {lesson.title}</summary>
        <Material item={lesson} />
        {lesson.materials.map(m => <div key={m.position}><strong>{m.title}</strong><Material item={m} /></div>)}
      </details>)}
    </section>)}
  </section>;
}

function ParticipantPage({ endpoint, ticket, receipt, title, onSchedule }) {
  const [details, setDetails] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [cancel, setCancel] = useState(false);
  const [link, setLink] = useState(null);
  const [copy, setCopy] = useState("");
  useEffect(() => {
    let active = true;
    participantRequest(endpoint, ticket, title ? "view" : "settings")
      .then(data => { if (active) { setDetails(data); onSchedule(data); } })
      .catch(() => { if (active) setError("Регистрация недоступна. Проверьте личную ссылку."); });
    return () => { active = false; };
  }, [ticket, endpoint, title, onSchedule]);

  const request = async (action, position) => {
    if (busy) return;
    setBusy(true);
    setError("");
    setLink(null);
    try {
      const data = await participantRequest(endpoint, ticket, action, position, action === "join" ? details?.schedule_revision : undefined);
      if (action === "cancel" && data.status === "cancelled") {
        setDetails(data);
        window.history.replaceState(null, "", window.location.pathname + window.location.search);
      } else if (action === "revoke" && data.status === "revoked") {
        setDetails(previous => ({ ...previous, reminders: false }));
        setCopy("Согласие отозвано, адрес для напоминаний удалён.");
      } else if (data.url && new URL(data.url).protocol === "https:") {
        setLink({ url: data.url, title: action === "join" ? "Войти в комнату" : "Перейти к предложению" });
      } else throw new Error();
    } catch {
      if (action === "join") {
        try { const latest = await participantRequest(endpoint, ticket, "view"); setDetails(latest); onSchedule(latest); } catch { /* no stale access */ }
      }
      setError("Действие не подтверждено. Проверьте актуальное расписание и попробуйте снова.");
    } finally { setBusy(false); }
  };
  if (details?.status === "cancelled") return <section className="event-ticket" role="status">
    <h2>Регистрация отменена</h2><p>Личная ссылка больше не действует.</p>
  </section>;
  return <section className="event-ticket" aria-labelledby="ticket-heading">
    <h2 id="ticket-heading">Моя регистрация</h2>
    {error ? <p role="alert">{error}</p> : null}
    {!details && !error ? <p role="status">Проверяем регистрацию…</p> : null}
    {details ? <>
      {title ? <p className="event-ticket-title">{title}</p> : <p>Публикация недоступна. Вы по-прежнему можете управлять своей заявкой.</p>}
      {receipt ? <p role="status">{receipt}</p> : null}
      <p>Сохраните личную ссылку для управления заявкой. Не передавайте её другим людям.</p>
      <button className="ghost" type="button" onClick={async () => {
        try { await navigator.clipboard.writeText(window.location.href); setCopy("Личная ссылка скопирована."); }
        catch { setCopy("Скопируйте адрес этой страницы из строки браузера."); }
      }}>Скопировать личную ссылку</button>
      {copy ? <p role="status">{copy}</p> : null}
      {!title ? null : details.sessions.length ? <>
        <h3>Расписание · {details.timezone}</h3>
        {details.sessions.map(session => <div className="event-session" key={session.position}>
          <strong>{session.start}{session.end ? " — " + session.end : ""}</strong>
          {session.available ? <button className="primary" type="button" disabled={busy} onClick={() => request("join", session.position)}>Получить ссылку для входа</button>
            : <span>Организатор пока не открыл вход</span>}
        </div>)}
      </> : <p>Организатор сообщит подробности участия.</p>}
      {details.offer ? <button className="ghost" type="button" disabled={busy} onClick={() => request("offer")}>Посмотреть предложение</button> : null}
      {link ? <p role="status"><a href={link.url} referrerPolicy="no-referrer" rel="noopener noreferrer" target="_blank">{link.title}</a></p> : null}
      <Purchases endpoint={endpoint} ticket={ticket} />
      <div className="event-ticket-actions">
        {details.reminders ? <button type="button" className="ghost" disabled={busy} onClick={() => request("revoke")}>Отозвать согласие на напоминания</button> : null}
        {cancel ? <>
          <p>Отменить регистрацию и отключить напоминания по этой заявке? Личная ссылка перестанет открывать и вебинар, и покупки. Если вы оплатили курс, сначала уточните у организатора другой способ доступа. Отмена участия не оформляет возврат денег.</p>
          <button type="button" className="primary" disabled={busy} onClick={() => request("cancel")}>Да, отменить регистрацию</button>
          <button type="button" className="ghost" disabled={busy} onClick={() => setCancel(false)}>Остаться</button>
        </> : <button type="button" className="ghost" disabled={busy} onClick={() => setCancel(true)}>Отменить участие</button>}
      </div>
    </> : null}
  </section>;
}

function participantTicket() {
  return new URLSearchParams(location.hash.slice(1)).get("participant") || "";
}

export function PublicEventLanding({ apiBase, identity }) {
  const [state, setState] = useState({ loading: true, content: null, error: "" });
  const syncSchedule = useCallback(data => {
    if (Array.isArray(data.sessions)) setState(previous => ({ ...previous, schedule: {
      sessions: data.sessions, timezone: data.timezone, schedule_revision: data.schedule_revision
    }}));
  }, []);
  const [ticket, setTicket] = useState(participantTicket);

  const [email, setEmail] = useState("");
  const [consent, setConsent] = useState(false);
  const [receipt, setReceipt] = useState("");
  const [registrationError, setRegistrationError] = useState("");
  const [registering, setRegistering] = useState(false);
  // P3-45: the server offers the versioned reminder-consent text only when the feature is on; unchecked by default.
  const [reminderOffer, setReminderOffer] = useState(null);
  const [reminderConsent, setReminderConsent] = useState(false);
  const [revokeStatus, setRevokeStatus] = useState("");
  const pendingRegistration = useRef(null);
  useEffect(() => {
    function updateTicket() {
      setReceipt("");
      setTicket(participantTicket());
    }
    window.addEventListener("hashchange", updateTicket);
    return () => window.removeEventListener("hashchange", updateTicket);
  }, []);
  const registrationEndpoint = apiBase.replace(/\/$/, "") + "/public-site/events/"
    + encodeURIComponent(identity.tenantId) + "/" + encodeURIComponent(identity.businessId)
    + "/" + encodeURIComponent(identity.eventId) + "/registrations";
  const registerInterest = async (event) => {
    event.preventDefault();
    if (!state.content || !consent || registering) return;
    setRegistering(true);
    setRegistrationError("");
    const normalizedEmail = String(email).trim().toLowerCase();
    if (!pendingRegistration.current || pendingRegistration.current.email !== normalizedEmail) {
      const secret = Array.from(crypto.getRandomValues(new Uint8Array(32)), byte => byte.toString(16).padStart(2, "0")).join("");
      pendingRegistration.current = { email: normalizedEmail, key: crypto.randomUUID(), secret };
    }
    try {
      const response = await fetch(registrationEndpoint, {
        method: "POST", credentials: "omit", cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Idempotency-Key": pendingRegistration.current.key },
        body: JSON.stringify({ email: normalizedEmail, consent: true, participant_key: pendingRegistration.current.secret,
          ...(reminderOffer ? { reminder_consent: reminderConsent, reminder_consent_version: reminderOffer.version } : {}) })
      });
      const data = await response.json();
      if (!response.ok || !data.ok || data.delivery_enabled !== false || data.payment_status !== "not_requested") {
        throw new Error("Сервер не подтвердил заявку.");
      }
      if (data.personal_page && /^registration:[0-9a-f]{64}$/.test(data.registration_id)) {
        const access = data.registration_id.slice("registration:".length) + "." + pendingRegistration.current.secret;
        window.history.replaceState(null, "", "#participant=" + access);
        setTicket(access);
        setReceipt(data.reminder_contact_stored ? "Заявка получена. Согласие на напоминания сохранено." : "Заявка на участие получена.");
        setEmail("");
      } else {
        setReceipt("Заявка принята. Для доступа к ранее созданной регистрации используйте сохранённую личную ссылку.");
      }
      pendingRegistration.current = null;
    } catch (error) {
      setRegistrationError(error.message || "Не удалось отправить заявку. Попробуйте снова.");
    } finally {
      setRegistering(false);
    }
  };

  const revokeReminders = async () => {
    try {
      const response = await fetch(registrationEndpoint.replace(/\/registrations$/, "/reminder-consent/revoke"), {
        method: "POST", credentials: "omit", cache: "no-store", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: String(email).trim().toLowerCase() })
      });
      if (!response.ok) throw new Error();
      setRevokeStatus("Согласие отозвано, адрес удалён.");
      setReminderConsent(false);
    } catch {
      setRevokeStatus("Не удалось отозвать согласие. Попробуйте снова.");
    }
  };

  useEffect(() => {
    let active = true;
    const endpoint = apiBase.replace(/\/$/, "") + "/public-site/events/"
      + encodeURIComponent(identity.tenantId) + "/" + encodeURIComponent(identity.businessId)
      + "/" + encodeURIComponent(identity.eventId);
    // This request is deliberately anonymous: the draft and owner's session
    // must never be sent to or rendered in the public participant page.
    fetch(endpoint, { credentials: "omit", cache: "no-store" })
      .then(async (response) => {
        if (!response.ok) throw new Error(response.status === 404 ? "Страница ещё не опубликована или недоступна." : "Страница временно недоступна.");
        const payload = await response.json();
        if (!payload.ok || !payload.content) throw new Error("Публикация не подтверждена сервером.");
        if (active) setReminderOffer(payload.reminder_consent && payload.reminder_consent.version ? payload.reminder_consent : null);
        return { content: payload.content, open: payload.registration_open !== false, schedule: payload.schedule };
      })
      .then((result) => { if (active) setState({ loading: false, ...result, error: "" }); })
      .catch((error) => { if (active) setState({ loading: false, content: null, error: error.message }); });
    return () => { active = false; };
  }, [apiBase, identity.tenantId, identity.businessId, identity.eventId]);

  return (
    <main className="event-public-shell">
      <div className="event-public-brand">{PUBLIC_BRAND} · Мероприятие</div>
      {state.loading ? <p role="status">Загружаем опубликованную страницу…</p> : null}
      {state.error && !ticket ? <p role="alert" className="error-box">{state.error}</p> : null}
      {ticket && !state.loading ? <ParticipantPage key={ticket} endpoint={registrationEndpoint.replace(/\/registrations$/, "/participant")}
        ticket={ticket} receipt={receipt} title={state.content?.hero_title} onSchedule={syncSchedule} /> : null}

      {state.content ? <>
        <EventLandingPreview content={state.content} registered={Boolean(ticket)} schedule={state.schedule} />
        {ticket ? null : !state.open ? <p className="event-ticket" role="status">Регистрация завершена.</p> : <form className="event-public-registration" onSubmit={registerInterest}>
          <h2>Оставить заявку на участие</h2>
          <label>Email для заявки
            <input type="email" required maxLength={254} autoComplete="email" value={email}
              disabled={registering || Boolean(receipt)}
              onChange={(event) => { setEmail(event.target.value); setReceipt(""); pendingRegistration.current = null; }} />
          </label>
          <label><input type="checkbox" required checked={consent} disabled={registering || Boolean(receipt)}
            onChange={(event) => setConsent(event.target.checked)} /> Согласен на регистрацию заявки на это мероприятие</label>
          {reminderOffer ? <label><input type="checkbox" checked={reminderConsent} disabled={registering || Boolean(receipt)}
            onChange={(event) => setReminderConsent(event.target.checked)} /> {reminderOffer.text}</label> : null}
          <button type="submit" className="primary" disabled={!consent || registering || Boolean(receipt)}>
            {registering ? "Отправляем…" : "Оставить заявку"}
          </button>
          {receipt ? <p role="status">{receipt}</p> : null}
          {registrationError ? <p role="alert">{registrationError}</p> : null}
          {reminderOffer ? <p><button type="button" disabled={!email} onClick={revokeReminders}>Отозвать согласие на напоминания</button>
            {revokeStatus ? <span role="status"> {revokeStatus}</span> : null}</p> : null}
        </form>}
      </> : null}
      {state.content ? <p className="event-public-footer">Данные страницы получены из опубликованной версии мероприятия.</p> : null}
    </main>
  );
}
