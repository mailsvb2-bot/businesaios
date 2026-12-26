import { useEffect, useRef, useState } from "react";

const names = { draft: "Черновик", scheduled: "Запланирована", cancelled: "Отменена", published: "Отмечена владельцем", failed: "Ошибка", retired: "В архиве" };
const channels = { telegram: "Telegram", vk: "ВКонтакте", max: "MAX", other: "Другой канал" };

export function PublicationCalendarWorkspace({ baseApi, apiKey, tenantId, businessId, getJson, postJson }) {
  const [snapshot, setSnapshot] = useState(null), [page, setPage] = useState(0);
  const [message, setMessage] = useState(""), [selected, setSelected] = useState("");
  const epoch = useRef(0);
  const [channel,setChannel]=useState("telegram"),[title,setTitle]=useState(""),[body,setBody]=useState(""),[start,setStart]=useState("");
  const [busy,setBusy]=useState(false),[attempt,setAttempt]=useState(null),[notice,setNotice]=useState("");
  const view = snapshot?.key === apiKey ? snapshot?.view : null;
  const item = view?.publications.find(row => row.pub_id === selected);
  const reload = async (target, version) => {
    try {
      const next = await getJson(`${baseApi}/business-workspace/publications?page=${target}`, { "X-API-Key": apiKey });
      if (version === epoch.current && next.tenant_id === tenantId && next.business_id === businessId) {
        setSnapshot({ key: apiKey, view: next }); setMessage("");
      }
    } catch (reason) {
      if (version === epoch.current) {
        setSnapshot(null); setSelected("");
        setMessage(reason.httpStatus === 403 ? "Календарь доступен после подтверждения прав управления бизнесом." : "Календарь недоступен.");
      }
    }
  };
  useEffect(() => {
    const version = ++epoch.current;
    setSnapshot(null); setSelected(""); setMessage(""); setBusy(false);setAttempt(null);setNotice("");
    if (apiKey) reload(page, version);
    return () => { epoch.current++; };
  }, [apiKey, baseApi, tenantId, businessId, page]);
  const canWrite=!!postJson&&view?.read_only===false&&!!view.actor_id&&!busy;
  async function submit(op,fields,question){
    if(!canWrite||!window.confirm(question))return;
    const request={action_type:"business_admin@v1",payload:{tenant_id:tenantId,business_id:businessId,user_id:view.actor_id,channel:"web",op,arg:JSON.stringify({...fields,timezone:view.business_timezone})}};
    const fingerprint=JSON.stringify(request),key=attempt?.fingerprint===fingerprint?attempt.key:"publication-owner-"+crypto.randomUUID();
    setAttempt({fingerprint,key});setBusy(true);setNotice("");const version=++epoch.current;
    try{
      const answer=await postJson(`${baseApi}/actions/execute`,request,{"X-API-Key":apiKey,"X-Action-ID":key,"X-Idempotency-Key":key});
      if(version!==epoch.current)return;
      if(answer.status==="verified"){setAttempt(null);setNotice("Календарь изменён. Внешняя отправка не запускалась.");if(op==="post_add"){setTitle("");setBody("");setSelected(answer.details?.publication_result?.publication?.pub_id||"");}}
      else setNotice("Изменение не подтверждено. Проверьте перечитанный календарь.");
    }catch{if(version===epoch.current)setNotice("Ответ не получен. Календарь перечитывается; повтор автоматически не выполняется.");}
    finally{if(version===epoch.current){await reload(page,version);setBusy(false);}}
  }
  const coords=item?{pub_id:item.pub_id,revision:item.revision}:null;
  const stamp = ms => ms ? new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short", timeZone: view?.business_timezone || "UTC" }).format(ms) : "—";
  if (!apiKey) return null;
  return <section className="panel" aria-labelledby="publication-calendar">
    <h2 id="publication-calendar">Календарь публикаций</h2>
    <p>История и расписание. Внешняя отправка не подтверждается отметкой владельца.</p>
    {message && <p role="status">{message}</p>}
    {notice&&<p role="status">{notice}</p>}
    <button className="ghost" disabled={busy} onClick={() => reload(page, ++epoch.current)}>Обновить календарь</button>
    {view && <>
      <p>Часовой пояс: {view.business_timezone}. Пора опубликовать: {view.due}</p>
      {view.read_only===false&&postJson?<section aria-label="Черновик публикации">
        <h3>Подготовить черновик</h3>
        <label>Канал публикации<select value={channel} onChange={e=>setChannel(e.target.value)}>{Object.entries(channels).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
        <label>Заголовок публикации<input maxLength="180" value={title} onChange={e=>setTitle(e.target.value)}/></label>
        <label>Текст публикации<textarea maxLength="4000" value={body} onChange={e=>setBody(e.target.value)}/></label>
        <button className="primary" disabled={!canWrite||!title.trim()||!body.trim()||title.includes("|")} onClick={()=>submit("post_add",{channel,title,body},"Сохранить черновик? Ничего не отправляется.")}>Сохранить черновик</button>
      </section>:<p>Для изменения расписания откройте меню публикаций в боте командой <code>/posts</code>.</p>}
      <ul>{view.publications.map(row => <li key={row.pub_id}>
        <button className="ghost" disabled={busy} onClick={() => {setSelected(row.pub_id);setStart("");}}>{row.title} — {channels[row.channel]} · {names[row.status]} · {stamp(row.scheduled_ms || row.published_ms || row.created_ms)}</button>
      </li>)}</ul>
      <button disabled={busy||!page} onClick={() => setPage(page - 1)}>Назад</button>
      <button disabled={busy||!view.has_next} onClick={() => setPage(page + 1)}>Далее</button>
      {item && <article>
        <h3>{item.title}</h3><p style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere"}}>{item.body}</p>
        <p>{names[item.status]} · {stamp(item.scheduled_ms)}</p>
        {item.failure_reason && <p>{item.failure_reason}</p>}
        {view.read_only===false&&postJson&&item.status!=="retired"&&<section aria-label="Управление публикацией">
          {["draft","scheduled"].includes(item.status)&&<><label>Время публикации в часовом поясе бизнеса<input type="datetime-local" value={start} onChange={e=>setStart(e.target.value)}/></label><button className="primary" disabled={!canWrite||!start} onClick={()=>submit("post_schedule",{...coords,local_start:start.replace("T"," ")},`Запланировать публикацию на ${start.replace("T"," ")} (${view.business_timezone})? Автоматической отправки не будет.`)}>Сохранить расписание</button></>}
          {item.status==="scheduled"&&<><button className="ghost" disabled={!canWrite} onClick={()=>submit("post_unschedule",coords,"Снять публикацию с расписания и вернуть в черновики?")}>Снять с расписания</button><button className="ghost" disabled={!canWrite} onClick={()=>submit("post_cancel",coords,"Отменить публикацию? Ничего не отправляется.")}>Отменить публикацию</button></>}
          {["draft","scheduled","failed"].includes(item.status)&&<button className="ghost" disabled={!canWrite} onClick={()=>submit("post_publish",{...coords,confirmed_manual_publication:true},"Вы уже самостоятельно опубликовали этот материал? Отметка владельца не доказывает внешнюю доставку.")}>Отметить опубликованной вручную</button>}
          <button className="ghost" disabled={!canWrite} onClick={()=>submit("post_retire",coords,"Архивировать запись календаря? Это не удаляет внешнюю публикацию.")}>Архивировать публикацию</button>
        </section>}
      </article>}
    </>}
  </section>;
}
