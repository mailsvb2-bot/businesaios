import {useLayoutEffect,useRef,useState} from "react";
import {candidatePayload,terms,validTerms,publicLink,validatePartnerRanking,validatePartnerProposal,partnerPreparationRetryable,REASONS} from "./partnerOpportunityReview.js";

const empty=()=>({partner_id:"",name:"",topics:"",followers:"",source_url:"",contact_value:"",competitor:false});
const blankProposal=()=>({business_name:"",offering:"",campaign_topic:"",target_url:""});
const proposalValid=p=>[p.business_name,p.offering,p.campaign_topic].every(x=>x.trim().length>0&&x.length<=240&&!/[\x00-\x1f]/.test(x))&&publicLink(p.target_url);
export function PartnerOpportunityWorkspace({tenantId,businessId,endpoint,auth,postJson,knownPartnerIds=[]}){
  const [audience,setAudience]=useState(""),[rows,setRows]=useState(()=>[empty()]),[ranking,setRanking]=useState(null);
  const [selected,setSelected]=useState(""),[proposal,setProposal]=useState(blankProposal),[draft,setDraft]=useState(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(""),[retryProposal,setRetryProposal]=useState(false);
  const generation=useRef(0),inflight=useRef(false),activeScope=useRef(null);
  activeScope.current={auth,tenantId,businessId,endpoint};
  useLayoutEffect(()=>{
    setAudience("");setRows([empty()]);setRanking(null);setSelected("");setProposal(blankProposal());setDraft(null);setError("");setRetryProposal(false);setBusy(false);
    return()=>{++generation.current;inflight.current=false;};
  },[auth,tenantId,businessId,endpoint]);
  const invalidate=()=>{++generation.current;setRanking(null);setSelected("");setProposal(blankProposal());setDraft(null);setError("");setRetryProposal(false);};
  const edit=(index,key,value)=>{invalidate();setRows(old=>old.map((row,i)=>i===index?{...row,[key]:value}:row));};
  const candidates=rows.map(candidatePayload),audienceTerms=terms(audience);
  const rankable=candidates.every(Boolean)&&new Set(candidates.map(x=>x?.partner_id)).size===rows.length&&validTerms(audienceTerms);
  const ownedRanking=ranking?.auth===auth&&ranking.tenantId===tenantId&&ranking.businessId===businessId&&ranking.endpoint===endpoint?ranking:null;
  const rankedCandidate=ownedRanking?.candidates.find(x=>x.partner_id===selected);
  const permitted=ownedRanking?.ranking.find(x=>x.partner_id===selected)?.eligible_for_manual_review===true;
  const begin=()=>{inflight.current=true;setBusy(true);setError("");return ++generation.current;};
  const current=epoch=>epoch===generation.current&&activeScope.current.auth===auth&&activeScope.current.tenantId===tenantId&&activeScope.current.businessId===businessId&&activeScope.current.endpoint===endpoint;
  const end=epoch=>{if(current(epoch)){inflight.current=false;setBusy(false);}};
  const rank=async e=>{
    e.preventDefault();if(inflight.current||!rankable)return;
    const epoch=begin();setRanking(null);setSelected("");setDraft(null);setProposal(blankProposal());setRetryProposal(false);
    try{
      const data=await postJson(endpoint+"/partner-opportunities/rank",{candidates,audience_terms:audienceTerms},auth);
      if(!current(epoch))return;
      const verified=validatePartnerRanking(data,tenantId,businessId,candidates);
      if(!verified)throw Error("unverified");
      setRanking({auth,tenantId,businessId,endpoint,candidates,ranking:verified});
    }catch{if(current(epoch))setError("Оценка не подтверждена. Проверьте зарегистрированные ID и публичные данные.");}
    finally{end(epoch);}
  };
  const prepare=async e=>{
    e.preventDefault();if(inflight.current||!rankedCandidate||!permitted||!proposalValid(proposal))return;
    const epoch=begin();setDraft(null);setRetryProposal(false);
    const reject=()=>{setError("Черновик не подтверждён: партнёр или данные не прошли проверку. Повторно оцените список.");setRanking(null);setSelected("");};
    try{
      const data=await postJson(endpoint+"/partner-opportunities/prepare",{candidate:rankedCandidate,...proposal},auth);
      if(!current(epoch))return;
      const verified=validatePartnerProposal(data,tenantId,businessId,selected);
      if(!verified){reject();return;}
      setDraft(verified);
    }catch(reason){
      if(current(epoch)){
        if(partnerPreparationRetryable(reason)){
          // This endpoint only prepares a local advisory; the next explicit
          // request rechecks canonical partner ownership and eligibility.
          setRetryProposal(true);
          setError("Ответ о черновике не подтверждён. Введённые данные сохранены в форме; актуальность партнёра будет проверена повторно. Повторная проверка не отправляет сообщение.");
        }else reject();
      }
    }
    finally{end(epoch);}
  };
  return <section className="recovery-box" aria-label="Оценка партнёрских возможностей">
    <h3>Оценка партнёрских возможностей</h3>
    <p>Оценка только существующих зарегистрированных партнёров по указанным владельцем публичным наблюдениям. Система не ищет и не проверяет эти сведения самостоятельно; баллы не являются прогнозом продаж. Никаких сообщений, расходов или автоматического согласия.</p>
    {knownPartnerIds.length>0&&<p>Идентификаторы из подтверждённых партнёрских рекомендаций: {knownPartnerIds.join(", ")}.</p>}
    <form onSubmit={rank}>
      <fieldset disabled={busy}><legend>Публичные наблюдения</legend>
        <label>Темы аудитории<input value={audience} onChange={e=>{invalidate();setAudience(e.target.value);}} placeholder="Например, тематика услуги, через запятую" maxLength={4800}/></label>
        {rows.map((row,index)=><fieldset key={index}><legend>Кандидат {index+1}</legend>
          <label>ID зарегистрированного партнёра<input value={row.partner_id} onChange={e=>edit(index,"partner_id",e.target.value)} maxLength={240}/></label>
          <label>Название организации<input value={row.name} onChange={e=>edit(index,"name",e.target.value)} maxLength={240}/></label>
          <label>Темы партнёра<input value={row.topics} onChange={e=>edit(index,"topics",e.target.value)} maxLength={4800}/></label>
          <label>Число подписчиков<input type="number" min="0" max="1000000000" step="1" value={row.followers} onChange={e=>edit(index,"followers",e.target.value)}/></label>
          <label>Публичный источник<input type="url" value={row.source_url} onChange={e=>edit(index,"source_url",e.target.value)} maxLength={2000}/></label>
          <label>Публичная деловая страница контактов<input type="url" value={row.contact_value} onChange={e=>edit(index,"contact_value",e.target.value)} maxLength={2000}/></label>
          <small>Только публичная деловая страница HTTPS, без персональных контактов, параметров ссылки, токенов и паролей. Не означает согласие на сообщение.</small>
          <label><input type="checkbox" checked={row.competitor} onChange={e=>edit(index,"competitor",e.target.checked)}/>Прямой конкурент</label>
          {rows.length>1&&<button type="button" className="ghost" onClick={()=>{invalidate();setRows(old=>old.filter((_,i)=>i!==index));}}>Убрать кандидата</button>}
        </fieldset>)}
        {rows.length<100&&<button type="button" className="ghost" onClick={()=>{invalidate();setRows(old=>[...old,empty()]);}}>Добавить кандидата</button>}
      </fieldset>
      <button type="submit" disabled={busy||!rankable}>Оценить список</button>
    </form>
    {error&&<p role="alert">{error}</p>}
    {ownedRanking?.ranking.map(r=>{
      const c=ownedRanking.candidates.find(x=>x.partner_id===r.partner_id);
      return <article key={r.partner_id} className="timeline-row" aria-label={c.name}>
        <strong>{c.name} · Ориентир {r.fit.toLocaleString("ru-RU")}/100</strong>
        <p>Ручной разбор {r.eligible_for_manual_review?"возможен":"недоступен"}. Разрешение на контакт отсутствует.</p>
        <p>Релевантность {r.relevance.toFixed(1)}; качество аудитории {r.audience_quality.toFixed(1)}; доступность {r.contactability.toFixed(1)}; совместимость {r.collaboration.toFixed(1)}; риск {r.risk.toFixed(1)}.</p>
        <ul>{r.reasons.map(reason=><li key={reason}>{REASONS[reason]}</li>)}</ul>
        {r.eligible_for_manual_review&&<button type="button" disabled={busy} onClick={()=>{setSelected(r.partner_id);setProposal(blankProposal());setDraft(null);setError("");setRetryProposal(false);}}>Подготовить черновик</button>}
      </article>;
    })}
    {rankedCandidate&&permitted&&<form onSubmit={prepare}>
      <p>Черновик для {rankedCandidate.name}. Не отправляется и не сохраняется автоматически.</p>
      {Object.entries({business_name:"Название вашего бизнеса",offering:"Предложение",campaign_topic:"Тема совместного материала",target_url:"Публичная ссылка предложения"}).map(([key,title])=>
        <label key={key}>{title}<input value={proposal[key]} disabled={busy} maxLength={key==="target_url"?2000:240} onChange={e=>{setDraft(null);setRetryProposal(false);setError("");setProposal(old=>({...old,[key]:e.target.value}));}}/></label>)}
      <button type="submit" disabled={busy||!proposalValid(proposal)}>{retryProposal?"Повторно проверить черновик без отправки":"Сформировать черновик для ручного согласования"}</button>
    </form>}
    {ownedRanking&&draft&&<div role="status"><h4>Черновик согласования</h4><p>Сообщение не отправлено. Публикация не выполнена. Требуется отдельное согласование.</p>
      <pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{draft.outreach_draft}</pre>
      <pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{draft.joint_content_draft}</pre></div>}
  </section>;
}
