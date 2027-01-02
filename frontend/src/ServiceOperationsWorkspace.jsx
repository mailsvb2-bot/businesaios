import { useEffect, useRef, useState } from "react";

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

const PAGE_SIZE=50;
const SLOT_FIELDS=["id","title","starts_at_ms","duration_min","status","revision","offering_id","web_editable"];
function validSlot(row, readback=false) {
  return row && Object.keys(row).length===SLOT_FIELDS.length && SLOT_FIELDS.every(k=>Object.hasOwn(row,k)) &&
    typeof row.id==="string" && !!row.id && typeof row.title==="string" &&
    Number.isSafeInteger(row.starts_at_ms) && Number.isSafeInteger(row.duration_min) && row.duration_min>=5 && row.duration_min<=480 &&
    Number.isSafeInteger(row.revision) && row.revision>=0 && [null,"string"].includes(row.offering_id===null?null:typeof row.offering_id) &&
    typeof row.web_editable==="boolean" && (readback?["open","booked","closed"]:["open","booked"]).includes(row.status);
}
function sameSlot(a,b) { return validSlot(a,true)&&validSlot(b,true)&&SLOT_FIELDS.every(k=>a[k]===b[k]); }
function localMinute(ms,zone) {
  const values=Object.fromEntries(new Intl.DateTimeFormat("en-CA",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).formatToParts(ms).map(p=>[p.type,p.value]));
  return `${values.year}-${values.month}-${values.day} ${values.hour}:${values.minute}`;
}
function validBookingView(result,tenantId,businessId,offerPage,slotPage) {
  if(result?.tenant_id!==tenantId||result?.business_id!==businessId||result.offer_page!==offerPage||result.slot_page!==slotPage||
      !/^[a-f0-9]{64}$/.test(result.view_revision||"") || !Array.isArray(result.offerings)||!Array.isArray(result.slots)||
      ![result.offers_total,result.slots_total,result.booked_total].every(v=>Number.isSafeInteger(v)&&v>=0) || result.booked_total>result.slots_total ||
      result.offerings.length!==Math.min(PAGE_SIZE,Math.max(0,result.offers_total-offerPage*PAGE_SIZE))||
      result.slots.length!==Math.min(PAGE_SIZE,Math.max(0,result.slots_total-slotPage*PAGE_SIZE))||
      new Set(result.offerings.map(o=>o?.id)).size!==result.offerings.length ||new Set(result.slots.map(s=>s?.id)).size!==result.slots.length||
      result.offerings.some(o=>typeof o.id!=="string"||!o.id||typeof o.title!=="string"||!Object.hasOwn(FORMAT,o.format))||
      result.slots.some(s=>!validSlot(s))||!result.booking_time_zone||
      !(result.action===null || (result.action?.tenant_id===tenantId&&result.action.business_id===businessId&&typeof result.action.actor_id==="string"&&!!result.action.actor_id))||
      !validReminderReview(result.reminder_review,result.slots)||!(result.slot_readback===null||validSlot(result.slot_readback,true))) return false;
  try {new Intl.DateTimeFormat("ru-RU",{timeZone:result.booking_time_zone}).format(new Date());return true;} catch{return false;}
}
function validReceipt(answer,op,fields,zone) {
  const receipt=answer?.details?.booking_result,slot=receipt?.slot;
  if(answer?.status!=="verified"||typeof receipt?.receipt_id!=="string"||!receipt.receipt_id||!validSlot(slot,true))return null;
  if(op==="add_slot")return slot.status==="open"&&slot.offering_id===fields.offering_id&&slot.title===fields.offering_title&&slot.duration_min===fields.duration_min&&localMinute(slot.starts_at_ms,zone)===fields.local_start?slot:null;
  if(slot.id!==fields.slot.id||slot.offering_id!==fields.slot.offering_id||slot.title!==fields.slot.title)return null;
  if(op==="close_slot")return slot.status==="closed"?slot:null;
  if(slot.status!=="open")return null;
  if(op==="edit_slot")return slot.duration_min===fields.duration_min&&slot.starts_at_ms===fields.slot.starts_at_ms?slot:null;
  if(op==="reschedule_slot")return slot.duration_min===fields.slot.duration_min&&localMinute(slot.starts_at_ms,zone)===fields.local_start?slot:null;
  return null;
}
export function ServiceOperationsWorkspace(props) {
  return <ScopedServiceOperationsWorkspace key={JSON.stringify([props.apiBase,props.apiKey,props.tenantId,props.businessId])} {...props}/>;
}
function ScopedServiceOperationsWorkspace({apiBase, apiKey, tenantId,businessId,getJson,initialGetJson=getJson,postJson}) {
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
  const [offerPage,setOfferPage]=useState(0),[slotPage,setSlotPage]=useState(0);
  const observed=useRef(null),locked=useRef(false),live=useRef(true);
  useEffect(()=>{live.current=true;return()=>{live.current=false}},[]);
  const endpoint=apiBase.replace(/\/$/,"")+"/business-workspace/commercial/services";
  const headers={"X-API-Key":apiKey};
  const pageUrl=(op,sp,id)=>endpoint+(!op&&!sp&&!id?"":`?offer_page=${op}&slot_page=${sp}${id?"&slot_id="+encodeURIComponent(id):""}`);
  const refreshFirst=()=>{
    observed.current=null;setSnapshot(null);setSelected("");setOffer("");setNewStart("");setNewDuration("");
    setOfferPage(0);setSlotPage(0);setRevision(n=>n+1);
  };
  useEffect(() => {
    let active = true;
    setSnapshot(null);setError("");
    if (!apiKey) return () => {active = false;};
    const initial = revision === 0 && offerPage === 0 && slotPage === 0;
    (initial ? initialGetJson : getJson)(pageUrl(offerPage,slotPage),headers)
      .then(result=>{
        if(!active)return;
        if(!validBookingView(result,tenantId,businessId,offerPage,slotPage))throw Error("service_scope");
        if(observed.current&&observed.current!==result.view_revision&&(offerPage||slotPage)){
          setNotice("Каталог или расписание изменились. Возвращаемся к первой странице.");refreshFirst();return;
        }
        observed.current=result.view_revision;setSnapshot(result);
      }).catch(reason=>{if(active)setError(reason?.message==="commercial_scope_access_denied"?"activation":"unavailable");});
    return()=>{active=false;};
  },[apiBase,apiKey,tenantId,businessId,revision,offerPage,slotPage,getJson,initialGetJson]);
  const offered=snapshot?.offerings.find(row=>row.id===offer);
  const slot=snapshot?.slots.find(row=>row.id===selected&&row.status==="open"&&row.web_editable===true);
  const canWrite=!!postJson&&!!snapshot?.action&&!busy&&!attempt;
  const validDuration=value=>/^\d+$/.test(value)&&Number(value)>=5&&Number(value)<=480;
  const execute=async(pending)=>{
    // A verified command receipt is different from a lost ACK. A readback
    // failure after a known receipt can only repeat the signed exact GET.
    if(locked.current||!live.current||(!pending.receipt&&(!postJson||!snapshot?.action||snapshot.action.actor_id!==pending.actor)))return;
    locked.current=true;setAttempt(pending);setBusy(true);setNotice("Сверяем команду с каноническим расписанием…");
    let receipt=pending.receipt;
    try{
      if(!receipt){
        const answer=await postJson(apiBase.replace(/\/$/,"")+"/actions/execute",pending.body,{...headers,"X-Action-ID":pending.key,"X-Idempotency-Key":pending.key});
        if(!live.current)return;
        const verified=validReceipt(answer,pending.op,pending.fields,pending.zone);
        if(!verified)throw Error("receipt_unverified");
        receipt=Object.freeze({...verified});
        setAttempt({...pending,receipt});
      }
      const fresh=await getJson(pageUrl(0,0,receipt.id),headers);
      if(!live.current)return;
      if(!validBookingView(fresh,tenantId,businessId,0,0)||fresh.action?.actor_id!==pending.actor||!sameSlot(receipt,fresh.slot_readback))throw Error("readback_unverified");
      setAttempt(null);setNotice("Изменение свободного времени подтверждено и сверено с расписанием.");
    }catch{if(live.current)setNotice(receipt?"Команда подтверждена сервером. Актуальное расписание ещё не сверено; повторим только проверку записи.":"Ответ или актуальное состояние не подтверждены. Повтор исходной команды использует прежний ключ; новая команда не была создана.");}
    finally{locked.current=false;if(live.current){setBusy(false);refreshFirst();}}
  };
  const submit=async(op,fields,confirmation)=>{
    if(!canWrite||locked.current||!window.confirm(confirmation))return;
    const zone=snapshot.booking_time_zone,actor=snapshot.action.actor_id;
    const body={action_type:"bookings@v1",payload:{tenant_id:tenantId,business_id:businessId,user_id:actor,channel:"web",op,arg:JSON.stringify({...fields,timezone:zone})}};
    await execute({body,key:"booking-owner-"+crypto.randomUUID(),actor,op,fields,zone});
  };
  const changePage=(kind,next)=>{
    if(busy||locked.current)return;
    // Returning to page zero is still a user read, not bootstrap.
    setRevision(n=>n+1);setSnapshot(null);
    if(kind==="offer"){setOffer("");setOfferPage(next);}
    else{setSelected("");setNewStart("");setNewDuration("");setSlotPage(next);}
  };
  const pagination=(kind,current,total)=><div aria-label={kind==="offer"?"Страницы предложений":"Страницы записей"}>
    <p>Страница {current+1} из {Math.max(1,Math.ceil(total/PAGE_SIZE))}; всего {total}.</p>
    <button type="button" className="ghost" disabled={busy||current===0} onClick={()=>changePage(kind,current-1)}>Назад</button>
    <button type="button" className="ghost" disabled={busy||(current+1)*PAGE_SIZE>=total||current===10000} onClick={()=>changePage(kind,current+1)}>Далее</button>
  </div>;
  const localTime = value => new Intl.DateTimeFormat("ru-RU", {dateStyle: "medium", timeStyle: "short", timeZone: snapshot.booking_time_zone}).format(new Date(value));
  return <section className="panel" aria-labelledby="service-operations-title">
    <div className="section-heading"><p className="eyebrow">Операционная работа</p><h2 id="service-operations-title">Предложения и записи</h2><p>Ваш каталог предложений и расписание для процессов, в которых клиент выбирает время. Для любого направления бизнеса.</p></div>
    <button type="button" className="ghost small" disabled={!apiKey||busy} onClick={refreshFirst}>Обновить предложения и записи</button>
    {error ? <p aria-live="polite">{error === "activation" ? "Каталог предложений недоступен. Проверьте организацию и текущие права доступа." : "Данные предложений и записей недоступны. Обновите список после проверки доступа."}</p> : !snapshot ? <p aria-live="polite">{apiKey ? "Загружаем данные бизнеса…" : "Откройте кабинет владельца."}</p> : <>
      <p className="muted-text">Активных предложений: {snapshot.offers_total}. Предстоящих записей: {snapshot.slots_total}, занято: {snapshot.booked_total}. Часовой пояс: {snapshot.booking_time_zone}.</p>
      <div className="form-grid">
        <div><h3>Каталог предложений</h3>{snapshot.offerings.length ? <ul>{snapshot.offerings.map(offer => <li key={offer.id}>{offer.title} · {FORMAT[offer.format] || offer.format}</li>)}</ul> : <p>{snapshot.offers_total?"На этой странице нет предложений.":"Пока нет активных предложений."}</p>}{pagination("offer",offerPage,snapshot.offers_total)}</div>
        <div><h3>Предстоящее расписание</h3>{snapshot.slots.length ? <ul>{snapshot.slots.map(slot => <li key={slot.id}><strong>{slot.title}</strong><br/>{localTime(slot.starts_at_ms)} · {slot.duration_min} мин · {slot.status === "booked" ? "Занято" : "Свободно"}</li>)}</ul> : <p>{snapshot.slots_total?"На этой странице нет записей.":"Предстоящих записей нет."}</p>}{pagination("slot",slotPage,snapshot.slots_total)}</div>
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
        <label>Предложение<select aria-label="Предложение" value={offer} onChange={e=>setOffer(e.target.value)}><option value="">Выберите предложение</option>{snapshot.offerings.map(o=><option key={o.id} value={o.id}>{o.title}</option>)}</select></label>
        <label>Начало свободного времени<input type="datetime-local" value={start} onChange={e=>setStart(e.target.value)}/></label>
        <label>Длительность свободного времени (минут)<input type="number" min="5" max="480" value={duration} onChange={e=>setDuration(e.target.value)}/></label>
        <button type="button" className="primary" disabled={!canWrite||!offered||!start||!validDuration(duration)} onClick={()=>submit("add_slot",{offering_id:offer,offering_title:offered.title,local_start:start.replace("T"," "),duration_min:Number(duration)},`Открыть время для «${offered.title}»: ${start.replace("T"," ")} (${snapshot.booking_time_zone}), ${duration} мин? Уведомления не отправляются.`)}>Открыть свободное время</button>
        <h3>Изменить свободное время</h3>
        <label>Свободное время<select aria-label="Свободное время" value={slot?selected:""} onChange={e=>{setSelected(e.target.value);setNewDuration(String(snapshot.slots.find(s=>s.id===e.target.value)?.duration_min||""));setNewStart("");}}><option value="">Выберите свободную запись</option>{snapshot.slots.filter(s=>s.status==="open"&&s.web_editable===true&&Number.isInteger(s.revision)).map(s=><option key={s.id} value={s.id}>{s.title} · {localTime(s.starts_at_ms)}</option>)}</select></label>
        {slot?<><label>Новая длительность (минут)<input type="number" min="5" max="480" value={newDuration} onChange={e=>setNewDuration(e.target.value)}/></label>
        <button type="button" className="ghost" disabled={!canWrite||!validDuration(newDuration)||Number(newDuration)===slot.duration_min} onClick={()=>submit("edit_slot",{slot,duration_min:Number(newDuration)},`Изменить длительность свободной записи «${slot.title}» с ${slot.duration_min} на ${newDuration} мин?`)}>Сохранить длительность</button>
        <label>Новое время записи<input type="datetime-local" value={newStart} onChange={e=>setNewStart(e.target.value)}/></label>
        <button type="button" className="ghost" disabled={!canWrite||!newStart} onClick={()=>submit("reschedule_slot",{slot,local_start:newStart.replace("T"," ")},`Перенести свободную запись «${slot.title}» с ${localTime(slot.starts_at_ms)} на ${newStart.replace("T"," ")} (${snapshot.booking_time_zone})?`)}>Перенести свободное время</button>
        <button type="button" className="ghost" disabled={!canWrite} onClick={()=>submit("close_slot",{slot},`Закрыть свободную запись «${slot.title}» на ${localTime(slot.starts_at_ms)}?`)}>Закрыть свободное время</button></>:null}
        <p>Занятые записи и время с историей записи клиента здесь не меняются: согласование выполняется отдельно. Деньги и уведомления не затрагиваются.</p>
      </section>:null}
    </>}
    {attempt?<section aria-label="Сверка предыдущей команды"><p>{attempt.receipt?"Сервер подтвердил команду; осталось проверить актуальное состояние записи. Команда не будет отправлена повторно.":"Предыдущая команда ещё не подтверждена; отправить новую команду можно только по отдельному решению."}</p>
      <button type="button" disabled={busy||(!attempt.receipt&&(!snapshot?.action||snapshot.action.actor_id!==attempt.actor))} onClick={()=>void execute(attempt)}>{attempt.receipt?"Сверить подтверждённую команду":"Повторить исходную команду"}</button>
      <button type="button" disabled={busy} onClick={()=>{if(window.confirm(attempt.receipt?"Команда подтверждена, но актуальная запись не сверена. Прекратить сверку и явно проверить расписание?":"Подтверждение предыдущей команды неизвестно. Не повторять её и явно выбрать новые данные?")){setAttempt(null);refreshFirst();setNotice(attempt.receipt?"Команда подтверждена. Актуальное расписание ещё не сверено. Сначала обновите его.":"Предыдущая команда не подтверждена. Сначала проверьте расписание.");}}}>{attempt.receipt?"Перейти к актуальному расписанию":"Не повторять прежнюю команду"}</button>
    </section>:null}
    {notice?<p role="status">{notice}</p>:null}
    <details><summary>Как добавить предложение и работать с расписанием в боте</summary>
      <p>В управляемом боте именно этого бизнеса выберите нужный бизнес через <code>/sales_business</code>, затем «Предложения» и «Записи». Укажите собственное предложение:</p>
      <p><code>/offering_add individual | Название | Описание</code></p><p><code>/price Название | 1500 RUB</code> (укажите фактическую цену).</p>
      <p>Откройте время в разделе записей. Например: <code>/add_slot ГГГГ-ММ-ДД ЧЧ:ММ 60 Название</code> (замените дату и время на реальные). После подключения и проверки поддерживаемого канала клиенту доступны расписание, запись, отмена и напоминания. Обновите эту страницу после изменений.</p>
      <p className="muted-text">Здесь показываются подтверждённые записи текущего бизнеса, без персональных данных клиентов. Если свободное время заняли до подтверждения, изменение будет отклонено.</p>
    </details>
  </section>;
}
