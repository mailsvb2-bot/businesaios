import { useEffect, useRef, useState } from "react";
import "./EventLandingWorkspace.css";

// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
function SafeList({ items }) {
  return Array.isArray(items) && items.length
    ? <ul>{items.map((item, index) => <li key={index}>{item}</li>)}</ul>
    : <p>Информация появится после уточнения организатором.</p>;
}

export function EventLandingPreview({ content }) {
  if (!content) return null;
  return (
    <article className={"event-public-card theme-" + (content.theme || "calm")}>
      <header className="event-public-hero">
        <p className="eyebrow">{content.eyebrow}</p>
        <h1>{content.hero_title}</h1>
        {content.hero_subtitle ? <p>{content.hero_subtitle}</p> : null}
      </header>
      <div className="event-public-grid">
        <section><h2>{content.audience_title}</h2><SafeList items={content.audience_points} /></section>
        <section><h2>{content.outcomes_title}</h2><SafeList items={content.outcome_points} /></section>
        <section><h2>{content.agenda_title}</h2><SafeList items={content.agenda_points} /></section>
        <section><h2>{content.speaker_title}</h2><p>{content.speaker_text || "Будет указано организатором."}</p></section>
      </div>
      {Array.isArray(content.faq) && content.faq.length ? (
        <section className="event-public-faq"><h2>{content.faq_title}</h2>
          {content.faq.map((item, index) => <details key={index}><summary>{item.question}</summary><p>{item.answer}</p></details>)}
        </section>
      ) : null}
      <footer className="event-public-cta"><h2>{content.cta_title}</h2><p>{content.cta_text}</p></footer>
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

export function PublicEventLanding({ apiBase, identity }) {
  const [state, setState] = useState({ loading: true, content: null, error: "" });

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
      pendingRegistration.current = { email: normalizedEmail, key: crypto.randomUUID() };
    }
    try {
      const response = await fetch(registrationEndpoint, {
        method: "POST", credentials: "omit", cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Idempotency-Key": pendingRegistration.current.key },
        body: JSON.stringify(reminderOffer
          ? { email: normalizedEmail, consent: true, reminder_consent: reminderConsent, reminder_consent_version: reminderOffer.version }
          : { email: normalizedEmail, consent: true })
      });
      const data = await response.json();
      if (!response.ok || !data.ok || data.delivery_enabled !== false || data.payment_status !== "not_requested") {
        throw new Error("Сервер не подтвердил заявку.");
      }
      setReceipt(data.reminder_contact_stored ? "Заявка получена. Пришлём напоминание на этот e-mail." : "Заявка на участие получена.");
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
        return payload.content;
      })
      .then((content) => { if (active) setState({ loading: false, content, error: "" }); })
      .catch((error) => { if (active) setState({ loading: false, content: null, error: error.message }); });
    return () => { active = false; };
  }, [apiBase, identity.tenantId, identity.businessId, identity.eventId]);

  return (
    <main className="event-public-shell">
      <div className="event-public-brand">{PUBLIC_BRAND} · Мероприятие</div>
      {state.loading ? <p role="status">Загружаем опубликованную страницу…</p> : null}
      {state.error ? <p role="alert" className="error-box">{state.error}</p> : null}

      {state.content ? <>
        <EventLandingPreview content={state.content} />
        <form className="event-public-registration" onSubmit={registerInterest}>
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
          <button type="submit" disabled={!consent || registering || Boolean(receipt)}>
            {registering ? "Отправляем…" : "Оставить заявку"}
          </button>
          {receipt ? <p role="status">{receipt} Напоминания и оплата здесь пока не подключены.</p> : null}
          {registrationError ? <p role="alert">{registrationError}</p> : null}
          {reminderOffer ? <p><button type="button" disabled={!email} onClick={revokeReminders}>Отозвать согласие на напоминания</button>
            {revokeStatus ? <span role="status"> {revokeStatus}</span> : null}</p> : null}
        </form>
      </> : null}
      <p className="event-public-footer">Данные страницы получены из опубликованной версии мероприятия.</p>
    </main>
  );
}
