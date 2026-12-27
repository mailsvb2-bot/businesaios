import { useEffect, useState } from "react";

// Uses the same catalog and appointment projections as the existing messenger owner.
const FORMAT = {individual: "Индивидуально", group: "Группа", event: "Мероприятие", online: "Онлайн", course: "Курс"};
const REMINDER_STATUS = {future:"Запланировано",unconfirmed:"Нет подтверждения",local_recorded:"Локальная запись, доставка не подтверждена",provider_accepted:"Принято провайдером, доставка не подтверждена",delivery_verified:"Доставка подтверждена",history_unavailable:"История провайдера недоступна",route_unavailable:"Маршрут записи недоступен"};
const REMINDER_CHANNELS = ["telegram","vk","max","line","viber","instagram","messenger","slack"];
function validReminderReview(rows, slots) {
  if (!Array.isArray(rows) || rows.length!==slots.filter(s=>s.status==="booked").length) return false;
  const seen=new Set();
  for(const row of rows) {
    const slot=slots.find(s=>s.id===row?.slot_id && s.status==="booked" && s.revision===row.revision);
    if(!slot || seen.has(slot.id) || typeof row.route_available!=="boolean" ||
        !(REMINDER_CHANNELS.includes(row.channel) || row.channel===null && !row.route_available) ||
        !Array.isArray(row.offsets) || row.offsets.length!==3 ||
        ![1440,180,15].every(minutes=>row.offsets.some(o=>o?.minutes===minutes && o.due_at_ms===slot.starts_at_ms-minutes*60000 &&
          Object.hasOwn(REMINDER_STATUS,o.status) && (o.status==="route_unavailable")===!row.route_available))) return false;
    seen.add(slot.id);
  }
  return true;
}

export function ServiceOperationsWorkspace({apiBase, apiKey, tenantId, businessId, getJson, initialGetJson = getJson, postJson}) {
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState(null);
  const [error, setError] = useState("");
  const [offer,setOffer]=useState("");
  const [start,setStart]=useState("");
  const [duration,setDuration]=useState("60");
  const [selected,setSelected]=useState("");
  const [newStart,setNewStart]=useState("");
  const [newDuration,setNewDuration]=useState("");
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState("");
  const [attempt,setAttempt]=useState(null);
  useEffect(() => {
    let active = true;
    setSnapshot(null);
    setError("");
    if (!apiKey) return () => {active = false;};
    (revision === 0 ? initialGetJson : getJson)(`${apiBase.replace(/\/$/, "")}/business-workspace/commercial/services`, {"X-API-Key": apiKey})
      .then(result => {
        if (!active) return;
        if (result?.tenant_id !== tenantId || result?.business_id !== businessId || !Array.isArray(result.offerings) || !Array.isArray(result.slots)) throw new Error("service_scope");
        new Intl.DateTimeFormat("ru-RU", {timeZone: result.booking_time_zone}).format(new Date());
        if (!result.booking_time_zone || ![result.offers_total, result.slots_total, result.booked_total].every(value => Number.isInteger(value) && value >= 0) || result.slots.some(slot => !["open", "booked"].includes(slot.status) || !Number.isFinite(slot.starts_at_ms))) throw new Error("service_data");
        if (result.reminder_review !== undefined && !validReminderReview(result.reminder_review,result.slots)) throw new Error("reminder_scope");
        setSnapshot(result);
      }).catch(reason => {if (active) setError(reason?.message === "commercial_scope_access_denied" ? "activation" : "unavailable");});
    return () => {active = false;};
  }, [apiBase, apiKey, tenantId, businessId, revision, getJson, initialGetJson]);
  const offered=snapshot?.offerings.find(row=>row.id===offer);
  const slot=snapshot?.slots.find(row=>row.id===selected && row.status==="open" && row.web_editable===true && Number.isInteger(row.revision));
  const canWrite=!!postJson && !!snapshot?.action && !busy;
  const validDuration=value=>/^\d+$/.test(value) && Number(value)>=5 && Number(value)<=480;
  const submit=async(op,fields,confirmation)=>{
    if(!canWrite || !window.confirm(confirmation))return;
    const body={action_type:"bookings@v1",payload:{tenant_id:snapshot.action.tenant_id,business_id:snapshot.action.business_id,user_id:snapshot.action.actor_id,channel:"web",op,arg:JSON.stringify({...fields,timezone:snapshot.booking_time_zone})}};
    const fingerprint=JSON.stringify(body);
    const key=attempt?.fingerprint===fingerprint?attempt.key:"booking-owner-"+crypto.randomUUID();
    setAttempt({fingerprint,key});setBusy(true);
    try{
      const answer=await postJson(`${apiBase.replace(/\/$/,"")}/actions/execute`,body,{"X-API-Key":apiKey,"X-Action-ID":key,"X-Idempotency-Key":key});
      setNotice(answer.status==="verified"?"Изменение свободного времени подтверждено.":"Изменение не подтверждено. Проверьте перечитанное расписание.");
      if(answer.status==="verified")setAttempt(null);
    }catch{setNotice("Ответ не получен. Расписание перечитывается; повтор автоматически не выполняется.");}
    finally{setBusy(false);setRevision(n=>n+1);}
  };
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
      {snapshot.reminder_review?.length ? <section aria-label="Напоминания по записям">
        <h3>Напоминания по записям</h3>
        <p>Основной маршрут записи. Отсутствие подтверждения не означает, что сообщение не доставлено. Дополнительные связанные каналы здесь не проверяются.</p>
        {snapshot.reminder_review.map(row=><details key={row.slot_id}><summary>{snapshot.slots.find(s=>s.id===row.slot_id).title} · {row.channel || "канал не подтверждён"}</summary>
          <ul>{row.offsets.map(item=><li key={item.minutes}>{localTime(item.due_at_ms)}: {REMINDER_STATUS[item.status]}</li>)}</ul>
          {!row.route_available && <p>Текущая привязка маршрута недоступна; запись остаётся занятой.</p>}
        </details>)}
      </section> : null}
      {postJson && snapshot.action ? <section aria-label="Управление свободным временем">
        <h3>Открыть время для предложения</h3>
        <label>Предложение<select value={offer} onChange={e=>setOffer(e.target.value)}><option value="">Выберите предложение</option>{snapshot.offerings.map(o=><option key={o.id} value={o.id}>{o.title}</option>)}</select></label>
        <label>Начало свободного времени<input type="datetime-local" value={start} onChange={e=>setStart(e.target.value)}/></label>
        <label>Длительность свободного времени (минут)<input type="number" min="5" max="480" value={duration} onChange={e=>setDuration(e.target.value)}/></label>
        <button type="button" className="primary" disabled={!canWrite||!offered||!start||!validDuration(duration)} onClick={()=>submit("add_slot",{offering_id:offer,offering_title:offered.title,local_start:start.replace("T"," "),duration_min:Number(duration)},`Открыть время для «${offered.title}»: ${start.replace("T"," ")} (${snapshot.booking_time_zone}), ${duration} мин? Уведомления не отправляются.`)}>Открыть свободное время</button>
        <h3>Изменить свободное время</h3>
        <label>Свободное время<select value={slot?selected:""} onChange={e=>{setSelected(e.target.value);setNewDuration(String(snapshot.slots.find(s=>s.id===e.target.value)?.duration_min||""));setNewStart("");}}><option value="">Выберите свободную запись</option>{snapshot.slots.filter(s=>s.status==="open"&&s.web_editable===true&&Number.isInteger(s.revision)).map(s=><option key={s.id} value={s.id}>{s.title} · {localTime(s.starts_at_ms)}</option>)}</select></label>
        {slot?<><label>Новая длительность (минут)<input type="number" min="5" max="480" value={newDuration} onChange={e=>setNewDuration(e.target.value)}/></label>
        <button type="button" className="ghost" disabled={!canWrite||!validDuration(newDuration)||Number(newDuration)===slot.duration_min} onClick={()=>submit("edit_slot",{slot,duration_min:Number(newDuration)},`Изменить длительность свободной записи «${slot.title}» с ${slot.duration_min} на ${newDuration} мин?`)}>Сохранить длительность</button>
        <label>Новое время записи<input type="datetime-local" value={newStart} onChange={e=>setNewStart(e.target.value)}/></label>
        <button type="button" className="ghost" disabled={!canWrite||!newStart} onClick={()=>submit("reschedule_slot",{slot,local_start:newStart.replace("T"," ")},`Перенести свободную запись «${slot.title}» с ${localTime(slot.starts_at_ms)} на ${newStart.replace("T"," ")} (${snapshot.booking_time_zone})?`)}>Перенести свободное время</button>
        <button type="button" className="ghost" disabled={!canWrite} onClick={()=>submit("close_slot",{slot},`Закрыть свободную запись «${slot.title}» на ${localTime(slot.starts_at_ms)}?`)}>Закрыть свободное время</button></>:null}
        <p>Занятые записи и время с историей записи клиента здесь не меняются: согласование выполняется отдельно. Деньги и уведомления не затрагиваются.</p>
      </section>:null}
    </>}
    {notice?<p role="status">{notice}</p>:null}
    <details><summary>Как добавить предложение и работать с расписанием в боте</summary>
      <p>В управляемом боте именно этого бизнеса выберите нужный бизнес через <code>/sales_business</code>, затем «Предложения» и «Записи». Укажите собственное предложение:</p>
      <p><code>/offering_add individual | Название | Описание</code></p><p><code>/price Название | 1500 RUB</code> (укажите фактическую цену).</p>
      <p>Откройте время в разделе записей. Например: <code>/add_slot ГГГГ-ММ-ДД ЧЧ:ММ 60 Название</code> (замените дату и время на реальные). После подключения и проверки поддерживаемого канала клиенту доступны расписание, запись, отмена и напоминания. Обновите эту страницу после изменений.</p>
      <p className="muted-text">Здесь показываются подтверждённые записи текущего бизнеса, без персональных данных клиентов. Если свободное время заняли до подтверждения, изменение будет отклонено.</p>
    </details>
  </section>;
}
