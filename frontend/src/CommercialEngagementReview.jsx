import {useEffect,useRef,useState} from "react";
import {validatedEngagementReview,REASONS,PRIORITIES,SUPPRESSION} from "./commercialEngagementReview.js";

const FLAGS={
  human_requested:"Клиент просит человека",
  sensitive_context:"Требуется деликатный ручной разбор",
  pricing_exception:"Необычный запрос по цене",
  negative_sentiment:"Клиент выразил недовольство",
  customer_opted_out:"Клиент отказался от контакта",
};
// The existing commercial context reader owns this assessment. The UI supplies
// owner-indicated flags only; no model confidence evidence is available here.
export function CommercialEngagementReview({context,endpoint,auth,postJson,onReread}){
  const [flags,setFlags]=useState(()=>Object.fromEntries(Object.keys(FLAGS).map(k=>[k,false])));
  const [attempts,setAttempts]=useState("0");
  const [result,setResult]=useState(null),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const active=useRef(true),inflight=useRef(false);
  useEffect(()=>{active.current=true;return()=>{active.current=false;};},[]);
  const change=(fn)=>{fn();setResult(null);};
  const admitted=context.lead_active&&context.customer_active&&context.conversation_open;
  const validAttempts=/^(?:0|[1-9][0-9]?|100)$/.test(attempts);
  const review=async e=>{
    e.preventDefault();
    if(inflight.current||error||!admitted||!validAttempts)return;
    inflight.current=true;setBusy(true);setResult(null);setError("");
    try{
      const data=await postJson(endpoint+"/leads/"+encodeURIComponent(context.lead_id)+"/engagement-review",
        {expected_fingerprint:context.context_fingerprint,model_confidence:0,...flags,failed_attempts:Number(attempts)},auth);
      if(!active.current)return;
      const verified=validatedEngagementReview(data,context,flags);
      if(!verified)throw Error("unverified_engagement");
      setResult(verified);
    }catch{
      if(active.current)setError("Результат не подтверждён. Перечитайте текущую карточку перед повторной проверкой.");
    }finally{
      inflight.current=false;
      if(active.current)setBusy(false);
    }
  };
  return <section className="conversion-readiness" aria-label="Проверка коммерческого контакта">
    <h4>Проверка коммерческого контакта</h4>
    <p>Подтверждённая уверенность модели неизвестна. Используется консервативная проверка, не прогноз покупки и не разрешение на рассылку.</p>
    {!admitted?<p>Карточка закрыта или недоступна для подготовки контакта.</p>:<form onSubmit={review}>
      <fieldset disabled={busy||!!error}><legend>Признаки, которые отметил владелец</legend>
        {Object.entries(FLAGS).map(([key,title])=><label key={key}><input type="checkbox" checked={flags[key]} onChange={e=>change(()=>setFlags(v=>({...v,[key]:e.target.checked})))}/>{title}</label>)}
        <label>Число известных неудачных попыток<input type="number" min="0" max="100" step="1" value={attempts} onChange={e=>change(()=>setAttempts(e.target.value))}/></label>
      </fieldset>
      <button type="submit" disabled={busy||!validAttempts||!!error}>Проверить необходимость ручного разбора</button>
    </form>}
    {error?<><p role="alert">{error}</p><button type="button" onClick={onReread}>Перечитать текущую карточку</button></>:null}
    {result?<div role="status">
      <p>{SUPPRESSION[result.suppression_reason]}</p>
      {result.handoff?<><p>Основание ручного разбора: {REASONS[result.handoff_reason]}.</p>
        <p>Приоритет: {PRIORITIES[result.handoff_priority]}</p></>:null}
      <p>Разбор не поставлен в очередь. Сообщение не отправлено. Это проверка, а не сохранённое действие.</p>
      {result.handoff&&result.suppression_reason==="operator_review_required"&&!flags.sensitive_context?<small>Для назначения ответственного или планирования локальной работы используйте действия CRM по этому обращению. Внешний контакт требует отдельного согласования.</small>:null}
    </div>:null}
  </section>;
}
