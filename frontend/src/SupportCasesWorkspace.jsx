import { useEffect, useRef, useState } from "react";
import {isSupportConsentState,isSupportConsentAudit,consentAuditAfterReceipt} from "./supportConsentEvidence.js";

/** Owner support inbox. All state comes from the authenticated canonical API. */
// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
export function SupportCasesWorkspace(props) {
  return <ScopedSupportCasesWorkspace key={JSON.stringify([props.apiBase,props.apiKey])} {...props}/>;
}
function ScopedSupportCasesWorkspace({ apiBase, apiKey, getJson, postJson }) {
  const [cases, setCases] = useState([]);
  const [category, setCategory] = useState("technical");
  const [summary, setSummary] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [caseHistory, setCaseHistory] = useState(null);
  const [diagnosticAccess, setDiagnosticAccess] = useState({});
  const [durationSeconds, setDurationSeconds] = useState(900);
  const [diagnosticPending,setDiagnosticPending] = useState(null);
  const consentLock=useRef(false),live=useRef(true);
  useEffect(()=>{live.current=true;return()=>{live.current=false}},[]);
  useEffect(()=>{
    const next=Math.min(...Object.values(diagnosticAccess).filter(value=>value.active).map(value=>value.expires_at_ms));
    if(!Number.isFinite(next))return;
    const timer=setTimeout(()=>setDiagnosticAccess(previous=>Object.fromEntries(Object.entries(previous)
      .filter(([,value])=>!value.active||value.expires_at_ms>Date.now()))),Math.min(2147483647,Math.max(1,next-Date.now())));
    return()=>clearTimeout(timer);
  },[diagnosticAccess]);
  const [historyBusy, setHistoryBusy] = useState("");
  const [historyError, setHistoryError] = useState(null);
  const historyEpoch = useRef(0);
  const pending = useRef(null);
  const url = apiBase.replace(/\/$/, "") + "/business-workspace/support-cases";
  const headers = apiKey ? { "X-API-Key": apiKey } : {};

  useEffect(() => {
    let active = true;
    if (!apiKey) return () => { active = false; };
    getJson(url, headers)
      .then((payload) => { if (active) setCases(Array.isArray(payload?.cases) ? payload.cases : []); })
      .catch((reason) => { if (active) setError("Не удалось загрузить обращения: " + (reason.message || "ошибка сети")); });
    return () => { active = false; };
  }, [url, apiKey, getJson]);

  const toggleHistory = async (item) => {
    if (!apiKey || busy || historyBusy) return;
    if (caseHistory?.case_id === item.id) {
      historyEpoch.current += 1;
      setCaseHistory(null);
      setHistoryError(null);
      return;
    }
    const epoch = ++historyEpoch.current;
    setCaseHistory(null);
    setHistoryBusy(item.id);
    setHistoryError(null);
    try {
      const data = await getJson(url + "/" + encodeURIComponent(item.id) + "/history", headers);
      if (epoch !== historyEpoch.current) return;
      if (data?.case_id !== item.id || !Array.isArray(data.entries) ||
          !Number.isInteger(data.revision) || !Number.isInteger(data.total) ||
          data.total < data.entries.length) {
        throw new Error("Сервер вернул некорректную историю.");
      }
      setCaseHistory(data);
    } catch (reason) {
      if (epoch === historyEpoch.current) setHistoryError({ caseId: item.id, message: "Не удалось получить историю: " + (reason.message || "ошибка сети") });
    } finally {
      if (epoch === historyEpoch.current) setHistoryBusy("");
    }
  };

  const refresh = async () => {
    if (busy || !apiKey) return;
    setBusy("refresh");
    setDiagnosticAccess({});
    setError("");
    try {
      const payload = await getJson(url, headers);
      setCases(Array.isArray(payload?.cases) ? payload.cases : []);
      historyEpoch.current += 1;
      setCaseHistory(null);
      setHistoryBusy("");
      setHistoryError(null);
      setNotice("Статусы получены из защищённого журнала " + PUBLIC_BRAND + ".");
    } catch (reason) {
      setError("Не удалось обновить обращения: " + (reason.message || "ошибка сети"));
    } finally {
      setBusy("");
    }
  };

  const forgetAccess = caseId => setDiagnosticAccess(old => Object.fromEntries(Object.entries(old).filter(([id])=>id!==caseId)));
  const readAccess = async caseId => {
    const audit=await getJson(url+"/"+encodeURIComponent(caseId)+"/access",headers);
    if(!isSupportConsentAudit(audit,caseId))throw Error("consent_audit_unverified");
    return audit;
  };
  const displayAccess = (caseId,audit) => {
    if(live.current)setDiagnosticAccess(old=>({...old,[caseId]:audit}));
  };
  const accessState = async item => {
    if (busy || !apiKey || consentLock.current) return;
    consentLock.current=true;setBusy("access:"+item.id);setError("");forgetAccess(item.id);
    try {
      const audit=await readAccess(item.id);
      if(!live.current)return;
      if(diagnosticPending?.caseId===item.id&&diagnosticPending.receipt){
        if(!consentAuditAfterReceipt(audit,diagnosticPending.receipt))throw Error("stale_consent_audit");
        setDiagnosticPending(null);
        setNotice("Команда принята. Ниже актуальное состояние согласия из журнала.");
      }
      displayAccess(item.id,audit);
    } catch {if(live.current)setError("Не удалось подтвердить актуальный диагностический доступ.");}
    finally {consentLock.current=false;if(live.current)setBusy("");}
  };
  const executeConsent = async operation => {
    if(busy||!apiKey||consentLock.current)return;
    consentLock.current=true;setBusy("consent:"+operation.caseId);setError("");setNotice("");
    forgetAccess(operation.caseId);
    let known=operation.receipt;
    setDiagnosticPending(operation);
    try{
      if(!known){
        const result=await postJson(url+"/"+encodeURIComponent(operation.caseId)+"/"+operation.action+"-access",operation.body,headers);
        if(!live.current)return;
        // The API replay returns current state, not immutable command success.
        // Keep the accepted response as a lower fact-revision bound only.
        if(!isSupportConsentState(result,operation.caseId))throw Error("consent_receipt_unverified");
        known=result;
        setDiagnosticPending({...operation,receipt:known});
      }
      const audit=await readAccess(operation.caseId);
      if(!live.current)return;
      if(!consentAuditAfterReceipt(audit,known))throw Error("stale_consent_audit");
      displayAccess(operation.caseId,audit);
      setDiagnosticPending(null);
      setNotice("Команда принята. Ниже актуальное состояние согласия из журнала.");
    }catch{
      if(live.current)setError(known?
        "Команда принята, но актуальное состояние не подтверждено. Повторяем только чтение журнала.":
        "Ответ команды неизвестен. Исходная команда сохранена; повтор возможен только по вашему решению.");
    }finally{consentLock.current=false;if(live.current)setBusy("");}
  };
  const changeAccess = (item,action) => {
    if(busy||!apiKey||consentLock.current||diagnosticPending)return;
    const current=diagnosticAccess[item.id];
    if(!current||!isSupportConsentAudit(current,item.id))return;
    if(action==="revoke"&&(!current.active||!current.grant_id))return;
    if(action==="grant"&&(item.status!=="claimed"||current.active))return;
    const key="support-consent-"+crypto.randomUUID();
    const body=action==="grant"?{expected_case_revision:item.revision,duration_seconds:durationSeconds,idempotency_key:key}:
      {grant_id:current.grant_id,idempotency_key:key};
    void executeConsent({caseId:item.id,action,body,receipt:null});
  };

  const create = async (event) => {
    event.preventDefault();
    if (!apiKey || busy || summary.trim().length < 3) return;
    const signature = JSON.stringify([category, summary.trim()]);
    // A retry after a lost response must reuse its idempotency key.
    if (!pending.current || pending.current.signature !== signature) {
      pending.current = { signature, key: "support-" + crypto.randomUUID() };
    }
    setBusy("create");
    setError("");
    setNotice("");
    try {
      const created = await postJson(url, {
        category, summary: summary.trim(), idempotency_key: pending.current.key
      }, headers);
      if (!created?.id || created?.status !== "open") {
        throw new Error("Создание не подтверждено сервером. Проверьте историю обращений.");
      }
      // The POST response is already a durable server receipt. A later list
      // refresh must never retroactively turn a successful create into "failed".
      pending.current = null;
      setSummary("");
      setCases((previous) => [created, ...previous.filter((item) => item.id !== created.id)]);
      setNotice("Обращение зарегистрировано. Номер: " + created.id);
      try {
        const payload = await getJson(url, headers);
        if (Array.isArray(payload?.cases)) setCases(payload.cases);
      } catch {
        // Keep the confirmed case visible. The owner can refresh status later.
        setNotice("Обращение зарегистрировано. Номер: " + created.id + ". Список можно обновить позже.");
      }
    } catch (reason) {
      setError("Не удалось подтвердить создание: " + (reason.message || "ошибка сети") + ". Повторная отправка использует тот же идентификатор операции.");
    } finally {
      setBusy("");
    }
  };

  return (
    <section className="panel" aria-labelledby="business-support-title">
      <div className="panel-title-row">
        <div><p className="eyebrow">Помощь и обращения</p><h2 id="business-support-title">Поддержка</h2></div>
        <button type="button" className="ghost" disabled={Boolean(busy) || !apiKey} onClick={refresh}>Обновить статусы</button>
      </div>
      <p className="muted-text">Обращение привязано к вашему бизнесу. Не вставляйте в текст пароли, токены и ключи доступа.</p>
      {error ? <div className="error-box inline-error" role="alert">{error}</div> : null}
      {notice ? <p role="status">{notice}</p> : null}
      {diagnosticPending?<section aria-label="Сверка согласия на диагностику">
        <p>Состояние согласия по обращению {diagnosticPending.caseId} требует подтверждения.</p>
        <button type="button" className="ghost" disabled={Boolean(busy)} onClick={()=>void executeConsent(diagnosticPending)}>
          {diagnosticPending.receipt?"Повторить проверку журнала":"Повторить исходную команду согласия"}
        </button>
        {!diagnosticPending.receipt?<button type="button" className="ghost" disabled={Boolean(busy)}
          onClick={()=>{if(window.confirm("Не повторять предыдущую команду? Сначала заново проверьте актуальное согласие.")){forgetAccess(diagnosticPending.caseId);setDiagnosticPending(null);setNotice("Исходная команда не подтверждена. Проверьте согласие по обращению.");}}}>Не повторять команду согласия</button>:null}
      </section>:null}
      <form onSubmit={create}>
        <label>Тема
          <select value={category} disabled={Boolean(busy)} onChange={(e) => { setCategory(e.target.value); pending.current = null; }}>
            <option value="technical">Техническая проблема</option>
            <option value="integration">Интеграция</option>
            <option value="billing">Оплата</option>
            <option value="security">Безопасность</option>
            <option value="general">Общий вопрос</option>
          </select>
        </label>
        <label>Что произошло?
          <textarea value={summary} maxLength={1000} rows={3} disabled={Boolean(busy)}
            onChange={(e) => { setSummary(e.target.value); pending.current = null; }}
            placeholder="Опишите проблему без конфиденциальных данных" />
        </label>
        <button type="submit" className="primary" disabled={!apiKey || Boolean(busy) || summary.trim().length < 3}>
          {busy === "create" ? "Отправляем…" : "Создать обращение"}
        </button>
      </form>
      <h3>Мои обращения</h3>
      {cases.length === 0 ? <p className="muted-text">Обращений пока нет. После отправки здесь появится подтверждённый статус.</p> : (
        <ul>
          {cases.map((item) => (
            <li key={item.id}>
              <strong>{item.category} · {item.status === "open" ? "Открыто" : item.status === "claimed" ? "В работе" : item.status === "resolved" ? "Решено" : "Статус неизвестен"}</strong>
              <p>{item.summary}</p>
              <small>{item.id} · Изменено: {item.updated_at}</small>
              <div>
                <button type="button" className="ghost"
                  disabled={Boolean(busy) || Boolean(historyBusy)}
                  onClick={() => toggleHistory(item)}>
                  {historyBusy === item.id ? "Загружаем историю…" :
                    caseHistory?.case_id === item.id ? "Скрыть историю" : "Показать историю"}
                </button>
                {(
                  <button type="button" className="ghost" disabled={Boolean(busy)}
                    onClick={() => void accessState(item)}>
                    Проверить диагностический доступ
                  </button>
                )}
                {diagnosticAccess[item.id] ? (
                  <div aria-label={"Согласие на диагностику " + item.id}>
                    <p>Диагностика: {diagnosticAccess[item.id].active
                      ? "разрешена" : "запрещена"}.
                      Событий аудита: {diagnosticAccess[item.id].total ?? 0}.</p>
                    {diagnosticAccess[item.id].active ? (
                      <button type="button" className="ghost" disabled={Boolean(busy)||!!diagnosticPending}
                        onClick={() => void changeAccess(item, "revoke")}>
                        Отозвать согласие
                      </button>
                    ) : item.status === "claimed" ? (
                      <>
                        <label>Срок согласия
                          <select value={durationSeconds} disabled={Boolean(busy)||!!diagnosticPending}
                            onChange={(e) => setDurationSeconds(Number(e.target.value))}>
                            <option value={300}>5 минут</option>
                            <option value={900}>15 минут</option>
                            <option value={3600}>60 минут</option>
                          </select>
                        </label>
                        <button type="button" className="ghost" disabled={Boolean(busy)||!!diagnosticPending}
                          onClick={() => void changeAccess(item, "grant")}>
                          Разрешить ограниченную диагностику
                        </button>
                      </>
                    ) : null}
                    <ol>
                      {diagnosticAccess[item.id].entries.map((entry, index) => (
                        <li key={index}>
                          {entry.action === "granted" ? "Согласие выдано" :
                           entry.action === "revoked" ? (entry.actor_role === "operator" ? "Доступ прекращён оператором" : "Согласие отозвано") : "Просмотр диагностики"}
                          {" · "}{new Date(entry.at_ms).toLocaleString("ru-RU")}
                        </li>
                      ))}
                    </ol>
                  </div>
                ) : null}
                {historyError?.caseId === item.id && !historyBusy ? <p role="alert">{historyError.message}</p> : null}
                {caseHistory?.case_id === item.id ? (
                  <div aria-label={"История обращения " + item.id}>
                    <p className="muted-text">Подтверждено событий: {caseHistory.total}
                      {caseHistory.truncated ? " · Показаны последние " + caseHistory.entries.length : ""}
                    </p>
                    <ol>
                      {caseHistory.entries.map((event) => (
                        <li key={event.revision}>
                          {event.action === "created" ? "Создано" :
                            event.action === "claimed" ? "Взято в работу" :
                            event.action === "released" ? "Возвращено в очередь" :
                            event.action === "migration_requeued" ? "Возвращено в очередь при переносе" :
                            event.action === "resolved" ? "Решено" : "Действие неизвестно"}
                          {" · "}{event.occurred_at}{event.source === "clientplatform" ? " · Из истории ClientPlatform" : ""}
                        </li>
                      ))}
                    </ol>
                  </div>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
