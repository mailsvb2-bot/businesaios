import { useEffect, useRef, useState } from "react";

const names = { draft: "Черновик", scheduled: "Запланирована", cancelled: "Отменена", published: "Отмечена владельцем", failed: "Ошибка", retired: "В архиве" };
const channels = { telegram: "Telegram", vk: "ВКонтакте", max: "MAX", other: "Другой канал" };

export function PublicationCalendarWorkspace({ baseApi, apiKey, tenantId, businessId, getJson, postJson }) {
  const [snapshot, setSnapshot] = useState(null), [page, setPage] = useState(0);
  const [message, setMessage] = useState(""), [selected, setSelected] = useState("");
  const epoch = useRef(0), locked = useRef(false);
  const [channel,setChannel]=useState("telegram"),[title,setTitle]=useState(""),[body,setBody]=useState(""),[start,setStart]=useState("");
  const [busy,setBusy]=useState(false),[attempt,setAttempt]=useState(null),[notice,setNotice]=useState("");
  const [receipt,setReceipt]=useState(null);
  const scopeKey=JSON.stringify([baseApi,tenantId,businessId,apiKey]);
  const [activeScope,setActiveScope]=useState(null);
  const inScope=activeScope===scopeKey;
  const view = inScope && snapshot?.scope === scopeKey ? snapshot.view : null;
  const item = view?.publications.find(row => row.pub_id === selected);
  const reload = async (target, version, publicationId = "") => {
    try {
      const locator = publicationId ? `&publication_id=${encodeURIComponent(publicationId)}` : "";
      const next = await getJson(`${baseApi}/business-workspace/publications?page=${target}${locator}`, { "X-API-Key": apiKey });
      if (version !== epoch.current) return;
      if (next.tenant_id !== tenantId || next.business_id !== businessId || !Array.isArray(next.publications)) {
        setReceipt(null); setSelected("");
        throw new Error("publication_scope_mismatch");
      }
      if (publicationId && (!Number.isInteger(next.page) || next.page < 0 || !next.publications.some(row => row.pub_id === publicationId))) {
        throw new Error("publication_selection_unconfirmed");
      }
      setPage(publicationId ? next.page : target);
      setSnapshot({ scope: scopeKey, view: next }); setMessage("");
    } catch (reason) {
      if (version === epoch.current) {
        setSnapshot(null);
        if (reason.httpStatus === 403 || reason.httpStatus === 401) {setReceipt(null); setSelected("");}
        setMessage(reason.httpStatus === 403 ? "Календарь доступен после подтверждения прав управления бизнесом." : "Текущий календарь не подтверждён. Обновите календарь перед изменениями.");
      }
    }
  };
  useEffect(() => {
    const version = ++epoch.current;
    locked.current=false;setActiveScope(scopeKey);setSnapshot(null); setSelected(""); setPage(0); setReceipt(null); setMessage(""); setBusy(false);setAttempt(null);setNotice("");
    setChannel("telegram");setTitle("");setBody("");setStart("");
    if (apiKey) reload(0, version);
    return () => { epoch.current++; };
  }, [apiKey, baseApi, tenantId, businessId]);
  const movePage = async target => {
    if (busy || locked.current) return;
    const version = ++epoch.current;
    setSelected(""); setStart(""); setBusy(true);setSnapshot(null);
    try { await reload(target, version); }
    finally { if (version === epoch.current) setBusy(false); }
  };
  const refresh = async () => {
    if (busy || locked.current) return;
    const version = ++epoch.current;
    setBusy(true);
    try { await reload(page, version, selected); }
    finally { if (version === epoch.current) setBusy(false); }
  };
  const canWrite=!!postJson&&view?.read_only===false&&!!view.actor_id&&!busy&&!attempt;
  const canRetry=!!postJson&&view?.read_only===false&&!!attempt&&view.actor_id===attempt.request.payload.user_id&&!busy;
  async function execute(pending){
    if(locked.current||!inScope||view?.read_only!==false||view.actor_id!==pending.request.payload.user_id)return;
    const {request,key,fields,op}=pending;
    locked.current=true;setAttempt(pending);setBusy(true);setNotice("");setReceipt(null);const version=++epoch.current;
    let targetId = fields.pub_id || "";
    try{
      const answer=await postJson(`${baseApi}/actions/execute`,request,{"X-API-Key":apiKey,"X-Action-ID":key,"X-Idempotency-Key":key});
      if(version!==epoch.current)return;
      const result = answer.details?.publication_result;
      const confirmed = result?.publication;
      const status = {post_add:"draft",post_schedule:"scheduled",post_unschedule:"draft",post_cancel:"cancelled",post_publish:"published",post_retire:"retired"}[op];
      if(answer.status==="verified" && result?.external_publication_verified===false && result.receipt_id && confirmed?.pub_id && confirmed.status===status && confirmed.revision===(op==="post_add"?1:fields.revision+1) && (op==="post_add" || confirmed.pub_id===targetId)){
        targetId=confirmed.pub_id;setSelected(targetId);setReceipt({scope:scopeKey,publication:confirmed});setAttempt(null);
        setNotice("Календарь изменён. Внешняя отправка не запускалась.");
        if(op==="post_add"){setTitle("");setBody("");}
      } else setNotice("Исходная операция не подтверждена. Текущее состояние календаря не доказывает её результат.");
    }catch{if(version===epoch.current)setNotice("Ответ не получен. Календарь перечитывается; повтор автоматически не выполняется.");}
    finally{if(version===epoch.current){await reload(page,version,targetId);if(version===epoch.current){locked.current=false;setBusy(false);}}}
  }
  async function submit(op,fields,question){
    if(!canWrite||locked.current||!window.confirm(question))return;
    const request={action_type:"business_admin@v1",payload:{tenant_id:tenantId,business_id:businessId,user_id:view.actor_id,channel:"web",op,arg:JSON.stringify({...fields,timezone:view.business_timezone})}};
    await execute({request,key:"publication-owner-"+crypto.randomUUID(),fields,op,question,publicationTitle:fields.title || item?.title || ""});
  }
  function abandon(){
    if(!attempt||busy||locked.current||!window.confirm("Результат исходной операции не подтверждён. Не повторять её и явно выбрать новые данные?"))return;
    setAttempt(null);setNotice("Исходная операция не подтверждена. Проверьте перечитанный календарь перед новой операцией.");
    setTitle("");setBody("");setStart("");
    void refresh();
  }
  const coords=item?{pub_id:item.pub_id,revision:item.revision}:null;
  const stamp = ms => ms ? new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short", timeZone: view?.business_timezone || "UTC" }).format(ms) : "—";
  if (!apiKey) return null;
  return <section className="panel" aria-labelledby="publication-calendar">
    <h2 id="publication-calendar">Календарь публикаций</h2>
    <p>История и расписание. Внешняя отправка не подтверждается отметкой владельца.</p>
    {inScope&&message && <p role="status">{message}</p>}
    {inScope&&notice&&<p role="status">{notice}</p>}
    {inScope&&receipt?.scope===scopeKey&&<p role="status">Последняя подтверждённая операция: {receipt.publication.title} · {names[receipt.publication.status]} · ревизия {receipt.publication.revision}. Это результат операции, не текущий статус.</p> }
    <button className="ghost" disabled={!inScope||busy} onClick={refresh}>Обновить календарь</button>
    {inScope&&attempt&&<section aria-label="Сверка предыдущей операции">
      <strong>{attempt.publicationTitle}</strong>
      <p>{attempt.question}</p>
      <p>Результат исходной операции не подтверждён. Повтор использует её прежний ключ и неизменённые данные. Новую операцию можно начать после сверки или отдельного решения.</p>
      <button type="button" className="ghost" disabled={!canRetry} onClick={()=>void execute(attempt)}>Повторить исходную операцию</button>
      <button type="button" className="ghost" disabled={busy} onClick={abandon}>Не повторять исходную операцию</button>
    </section>}
    {view && <>
      <p>Часовой пояс: {view.business_timezone}. Пора опубликовать: {view.due}</p>
      {view.read_only===false&&postJson?<section aria-label="Черновик публикации">
        <h3>Подготовить черновик</h3>
        <label>Канал публикации<select value={channel} disabled={busy||!!attempt} onChange={e=>setChannel(e.target.value)}>{Object.entries(channels).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
        <label>Заголовок публикации<input maxLength="180" disabled={busy||!!attempt} value={title} onChange={e=>setTitle(e.target.value)}/></label>
        <label>Текст публикации<textarea maxLength="4000" disabled={busy||!!attempt} value={body} onChange={e=>setBody(e.target.value)}/></label>
        <button className="primary" disabled={!canWrite||!title.trim()||!body.trim()||title.includes("|")} onClick={()=>submit("post_add",{channel,title,body},"Сохранить черновик? Ничего не отправляется.")}>Сохранить черновик</button>
      </section>:<p>Для изменения расписания откройте меню публикаций в боте командой <code>/posts</code>.</p>}
      <ul>{view.publications.map(row => <li key={row.pub_id}>
        <button className="ghost" disabled={busy} onClick={() => {setSelected(row.pub_id);setStart("");}}>{row.title} — {channels[row.channel]} · {names[row.status]} · {stamp(row.scheduled_ms || row.published_ms || row.created_ms)}</button>
      </li>)}</ul>
      <button disabled={busy||!page} onClick={() => movePage(page - 1)}>Назад</button>
      <button disabled={busy||!view.has_next} onClick={() => movePage(page + 1)}>Далее</button>
      {item && <article>
        <h3>{item.title}</h3><p style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere"}}>{item.body}</p>
        <p>{names[item.status]} · {stamp(item.scheduled_ms)}</p>
        {item.failure_reason && <p>{item.failure_reason}</p>}
        {view.read_only===false&&postJson&&item.status!=="retired"&&<section aria-label="Управление публикацией">
          {["draft","scheduled"].includes(item.status)&&<><label>Время публикации в часовом поясе бизнеса<input type="datetime-local" disabled={busy||!!attempt} value={start} onChange={e=>setStart(e.target.value)}/></label><button className="primary" disabled={!canWrite||!start} onClick={()=>submit("post_schedule",{...coords,local_start:start.replace("T"," ")},`Запланировать публикацию на ${start.replace("T"," ")} (${view.business_timezone})? Автоматической отправки не будет.`)}>Сохранить расписание</button></>}
          {item.status==="scheduled"&&<><button className="ghost" disabled={!canWrite} onClick={()=>submit("post_unschedule",coords,"Снять публикацию с расписания и вернуть в черновики?")}>Снять с расписания</button><button className="ghost" disabled={!canWrite} onClick={()=>submit("post_cancel",coords,"Отменить публикацию? Ничего не отправляется.")}>Отменить публикацию</button></>}
          {["draft","scheduled","failed"].includes(item.status)&&<button className="ghost" disabled={!canWrite} onClick={()=>submit("post_publish",{...coords,confirmed_manual_publication:true},"Вы уже самостоятельно опубликовали этот материал? Отметка владельца не доказывает внешнюю доставку.")}>Отметить опубликованной вручную</button>}
          <button className="ghost" disabled={!canWrite} onClick={()=>submit("post_retire",coords,"Архивировать запись календаря? Это не удаляет внешнюю публикацию.")}>Архивировать публикацию</button>
        </section>}
      </article>}
    </>}
  </section>;
}
