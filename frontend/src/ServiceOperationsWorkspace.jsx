import { useEffect, useState } from "react";

// Uses the same catalog and appointment projections as the existing messenger owner.
const FORMAT = {individual: "Индивидуально", group: "Группа", event: "Мероприятие", online: "Онлайн", course: "Курс"};

export function ServiceOperationsWorkspace({apiBase, apiKey, tenantId, businessId, getJson}) {
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setSnapshot(null);
    setError("");
    if (!apiKey) return () => {active = false;};
    getJson(`${apiBase.replace(/\/$/, "")}/business-workspace/commercial/services`, {"X-API-Key": apiKey})
      .then(result => {
        if (!active) return;
        if (result?.tenant_id !== tenantId || result?.business_id !== businessId || !Array.isArray(result.offerings) || !Array.isArray(result.slots)) throw new Error("service_scope");
        new Intl.DateTimeFormat("ru-RU", {timeZone: result.booking_time_zone}).format(new Date());
        if (!result.booking_time_zone || ![result.offers_total, result.slots_total, result.booked_total].every(value => Number.isInteger(value) && value >= 0) || result.slots.some(slot => !["open", "booked"].includes(slot.status) || !Number.isFinite(slot.starts_at_ms))) throw new Error("service_data");
        setSnapshot(result);
      }).catch(reason => {if (active) setError(reason?.message === "commercial_scope_access_denied" ? "activation" : "unavailable");});
    return () => {active = false;};
  }, [apiBase, apiKey, tenantId, businessId, revision, getJson]);
  const localTime = value => new Intl.DateTimeFormat("ru-RU", {dateStyle: "medium", timeStyle: "short", timeZone: snapshot.booking_time_zone}).format(new Date(value));
  return <section className="panel" aria-labelledby="service-operations-title">
    <div className="section-heading"><p className="eyebrow">Операционная работа</p><h2 id="service-operations-title">Предложения и записи</h2><p>Ваш каталог предложений и расписание для процессов, в которых клиент выбирает время. Для любого направления бизнеса.</p></div>
    <button type="button" className="ghost small" disabled={!apiKey} onClick={() => setRevision(n => n + 1)}>Обновить предложения и записи</button>
    {error ? <p aria-live="polite">{error === "activation" ? "Каталог предложений недоступен. Проверьте организацию и текущие права доступа." : "Данные предложений и записей недоступны. Обновите список после проверки доступа."}</p> : !snapshot ? <p aria-live="polite">{apiKey ? "Загружаем данные бизнеса…" : "Откройте кабинет владельца."}</p> : <>
      <p className="muted-text">Активных предложений: {snapshot.offers_total}. Предстоящих записей: {snapshot.slots_total}, занято: {snapshot.booked_total}. Часовой пояс: {snapshot.booking_time_zone}.</p>
      <div className="form-grid">
        <div><h3>Каталог предложений</h3>{snapshot.offerings.length ? <ul>{snapshot.offerings.map(offer => <li key={offer.id}>{offer.title} · {FORMAT[offer.format] || offer.format}</li>)}</ul> : <p>Пока нет активных предложений.</p>}{snapshot.offers_total > snapshot.offerings.length && <small>Показаны первые {snapshot.offerings.length}.</small>}</div>
        <div><h3>Предстоящее расписание</h3>{snapshot.slots.length ? <ul>{snapshot.slots.map(slot => <li key={slot.id}><strong>{slot.title}</strong><br/>{localTime(slot.starts_at_ms)} · {slot.duration_min} мин · {slot.status === "booked" ? "Занято" : "Свободно"}</li>)}</ul> : <p>Предстоящих записей нет.</p>}{snapshot.slots_total > snapshot.slots.length && <small>Показаны первые {snapshot.slots.length}.</small>}</div>
      </div>
    </>}
    <details><summary>Как добавить предложение и открыть время для клиента</summary>
      <p>В управляемом боте именно этого бизнеса выберите нужный бизнес через <code>/sales_business</code>, затем «Предложения» и «Записи». Укажите собственное предложение:</p>
      <p><code>/offering_add individual | Название | Описание</code></p><p><code>/price Название | 1500 RUB</code> (укажите фактическую цену).</p>
      <p>Откройте время в разделе записей. Например: <code>/add_slot ГГГГ-ММ-ДД ЧЧ:ММ 60 Название</code> (замените дату и время на реальные). После подключения и проверки поддерживаемого канала клиенту доступны расписание, запись, отмена и напоминания. Обновите эту страницу после изменений.</p>
      <p className="muted-text">Здесь показываются подтверждённые записи текущего бизнеса, без персональных данных клиентов. Изменения выполняются через существующего владельца в боте, не из этой панели.</p>
    </details>
  </section>;
}
