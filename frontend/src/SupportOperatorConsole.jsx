import { useEffect, useRef, useState } from "react";

/**
 * Phase-18 bounded support console. The server, not the browser, determines
 * tenant, business and operator identity from a scoped SUPPORT credential.
 * No credential persistence, owner impersonation, or cross-business fallback.
 */
// P3-50: public brand is ClientPlatform (internal code, APIs, audit text and e-mail subject keep BusinessAIOS).
const PUBLIC_BRAND = "ClientPlatform";
function SupportCaseHistory({ history }) {
  return (
    <div aria-label={"История обращения " + history.case_id}>
      <p className="muted-text">Подтверждено событий: {history.total}
        {history.truncated ? " · Показаны последние " + history.entries.length : ""}
      </p>
      <ol>
        {history.entries.map((entry) => (
          <li key={entry.revision}>
            {entry.action === "created" ? "Создано" :
              entry.action === "claimed" ? "Взято в работу" :
                entry.action === "released" ? "Возвращено в очередь" :
                entry.action === "migration_requeued" ? "Возвращено в очередь при переносе" : "Решено"}
            {" · "}{entry.occurred_at}{entry.source === "clientplatform" ? " · Из истории ClientPlatform" : ""}
          </li>
        ))}
      </ol>
    </div>
  );
}

export function SupportOperatorConsole({ apiBase }) {
  const [credential, setCredential] = useState("");
  const [session, setSession] = useState(null);
  const [cases, setCases] = useState([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [history, setHistory] = useState(null);
  const [diagnosticState, setDiagnosticState] = useState({});
  const [diagnosticReceipt, setDiagnosticReceipt] = useState({});
  const diagnosticPending = useRef(null);
  const [lookupId, setLookupId] = useState("");
  const [lookupCase, setLookupCase] = useState(null);
  const [historyBusy, setHistoryBusy] = useState("");
  const [historyError, setHistoryError] = useState(null);
  const historyEpoch = useRef(0);
  const pending = useRef(null);
  const [pendingTransition, setPendingTransition] = useState(null);
  const transitioning = useRef(false);
  const [queueVerified, setQueueVerified] = useState(false);
  const epoch = useRef(0);
  const base = apiBase.replace(/\/$/, "") + "/platform-support";

  const request = async (key, path, payload, signal) => {
    const response = await fetch(base + path, {
      method: payload ? "POST" : "GET",
      headers: { "X-API-Key": key, ...(payload ? { "Content-Type": "application/json" } : {}) },
      ...(payload ? { body: JSON.stringify(payload) } : {}),
      credentials: "omit",
      cache: "no-store",
      signal
    });
    const text = await response.text();
    let result = {};
    try { result = text ? JSON.parse(text) : {}; } catch { /* Invalid response is never treated as success. */ }
    if (!response.ok) {
      const failure = new Error(typeof result.detail === "string" ? result.detail : "HTTP " + response.status);
      failure.httpStatus = response.status;
      throw failure;
    }
    return result;
  };

  // An operator never retains a visible receipt after local expiry, and a
  // remote revocation is discovered even while the console is idle.
  useEffect(() => {
    if (!session) return;
    let cancelled = false;
    let checking = false;
    const active = Object.values(diagnosticState).filter((state) => state?.active);
    if (!active.length) return;
    const invalidate = (state) => {
      if (cancelled) return;
      setDiagnosticState((old) => old[state.case_id] === state
        ? { ...old, [state.case_id]: null } : old);
      setDiagnosticReceipt((old) => old[state.case_id]?.grant_id === state.grant_id
        ? { ...old, [state.case_id]: null } : old);
    };
    const recheck = async () => {
      if (checking) return;
      checking = true;
      try {
        await Promise.all(active.map(async (state) => {
          if (cancelled) return;
          if (Date.now() >= state.expires_at_ms) { invalidate(state); return; }
          const controller = new AbortController();
          const timeout = setTimeout(() => controller.abort(), 3000);
          try {
            const fresh = await request(session.key, "/cases/" + encodeURIComponent(state.case_id) + "/access", undefined, controller.signal);
            if (fresh?.case_id !== state.case_id || fresh.active !== true ||
                fresh.grant_id !== state.grant_id || fresh.expires_at_ms !== state.expires_at_ms ||
                Date.now() >= state.expires_at_ms) invalidate(state);
          } catch { invalidate(state); }
          finally { clearTimeout(timeout); }
        }));
      } finally { checking = false; }
    };
    const expires = Math.min(...active.map((state) => state.expires_at_ms));
    const deadline = setTimeout(() => {
      for (const state of active) if (Date.now() >= state.expires_at_ms) invalidate(state);
    }, Math.max(0, expires - Date.now()));
    const periodic = setInterval(() => void recheck(), 5000);
    return () => { cancelled = true; clearTimeout(deadline); clearInterval(periodic); };
  }, [session, diagnosticState]);

  const logout = () => {
    epoch.current += 1;
    historyEpoch.current += 1;
    setHistory(null);
    setDiagnosticState({});
    setDiagnosticReceipt({});
    diagnosticPending.current = null;
    setLookupId("");
    setLookupCase(null);
    setHistoryBusy("");
    setHistoryError(null);
    pending.current = null;
    transitioning.current = false;
    setPendingTransition(null);setQueueVerified(false);
    setCredential("");
    setSession(null);
    setCases([]);
    setBusy("");
    setError("");
    setNotice("");
  };

  const authenticate = async (event) => {
    event.preventDefault();
    const key = credential.trim();
    if (!key || busy) return;
    const generation = ++epoch.current;
    setBusy("login");
    setError("");
    setNotice("");
    try {
      const identity = await request(key, "/session");
      if (!identity.can_manage_cases || !identity.tenant_id || !identity.business_id || !identity.operator_id) {
        throw new Error("Сервер не подтвердил полномочия оператора.");
      }
      const queue = await request(key, "/cases");
      if (generation !== epoch.current) return;
      if (!Array.isArray(queue.cases)) throw new Error("Некорректный ответ очереди.");
      setCases(queue.cases);setQueueVerified(true);
      setSession({ key, identity });
      setCredential("");
      setNotice("Доступ подтверждён для бизнеса " + identity.business_id + ".");
    } catch (reason) {
      if (generation === epoch.current) setError("Не удалось открыть очередь: " + reason.message);
    } finally {
      if (generation === epoch.current) setBusy("");
    }
  };

  const refresh = async () => {
    if (!session || busy) return;
    const generation = epoch.current;
    historyEpoch.current += 1;
    setHistory(null);
    setLookupCase(null);
    setHistoryBusy("");
    setHistoryError(null);
    setDiagnosticState({});
    setDiagnosticReceipt({});
    setBusy("refresh");setQueueVerified(false);
    setError("");
    try {
      const queue = await request(session.key, "/cases");
      if (generation !== epoch.current) return;
      if (!Array.isArray(queue.cases)) throw new Error("Некорректный ответ очереди.");
      setCases(queue.cases);setQueueVerified(true);
      setNotice("Очередь обновлена из " + PUBLIC_BRAND + ".");
    } catch (reason) {
      if (generation !== epoch.current) return;
      if (reason.httpStatus === 401 || reason.httpStatus === 403) {
        logout();
        setError("Срок доступа истёк или права отозваны. Войдите повторно.");
      } else {
        setError("Не удалось обновить очередь; показаны прежние данные: " + reason.message);
      }
    } finally {
      if (generation === epoch.current) setBusy("");
    }
  };

  const toggleHistory = async (item) => {
    if (!session || busy || historyBusy) return;
    if (history?.case_id === item.id) {
      historyEpoch.current += 1;
      setHistory(null);
      setLookupCase(null);
      setHistoryError(null);
      return;
    }
    const generation = epoch.current;
    const requestEpoch = ++historyEpoch.current;
    setHistory(null);
    setHistoryBusy(item.id);
    setHistoryError(null);
    try {
      const result = await request(session.key, "/cases/" + encodeURIComponent(item.id) + "/history");
      if (generation !== epoch.current || requestEpoch !== historyEpoch.current) return;
      if (result?.case_id !== item.id || !Array.isArray(result.entries) ||
          !Number.isInteger(result.revision) || result.revision < item.revision ||
          !Number.isInteger(result.total) || result.total < result.entries.length ||
          result.entries.some((entry) => !Number.isInteger(entry.revision) ||
            !["created", "claimed", "released", "resolved", "migration_requeued"].includes(entry.action) ||
            typeof entry.occurred_at !== "string")) {
        throw new Error("Сервер вернул некорректную историю обращения.");
      }
      setHistory(result);
    } catch (reason) {
      if (generation !== epoch.current || requestEpoch !== historyEpoch.current) return;
      if (reason.httpStatus === 401 || reason.httpStatus === 403) {
        logout();
        setError("Доступ оператора отозван. Повторите вход.");
      } else {
        setHistoryError({ caseId: item.id, message: "Не удалось получить историю: " + reason.message });
      }
    } finally {
      if (generation === epoch.current && requestEpoch === historyEpoch.current) setHistoryBusy("");
    }
  };

  const searchHistory = async (event) => {
    event.preventDefault();
    if (!session || busy || historyBusy) return;
    const id = lookupId.trim().toLowerCase();
    if (!/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id)) {
      historyEpoch.current += 1;
      setHistory(null);
      setHistoryError({ caseId: id, message: "Введите корректный номер обращения (UUID)." });
      return;
    }
    if (history?.case_id === id && lookupCase?.id === id) return;
    const generation = epoch.current;
    const requestEpoch = ++historyEpoch.current;
    setHistory(null);
    setLookupCase(null);
    setHistoryBusy(id);
    setHistoryError(null);
    try {
      const detail = await request(session.key, "/cases/" + encodeURIComponent(id));
      if (generation !== epoch.current || requestEpoch !== historyEpoch.current) return;
      if (detail?.id !== id || detail.tenant_id !== session.identity.tenant_id ||
          detail.business_id !== session.identity.business_id ||
          typeof detail.summary !== "string" ||
          !["open", "claimed", "resolved"].includes(detail.status) ||
          !Number.isInteger(detail.revision) || detail.revision < 1) {
        throw new Error("Сервер вернул некорректные сведения об обращении.");
      }
      const trail = await request(session.key, "/cases/" + encodeURIComponent(id) + "/history");
      if (generation !== epoch.current || requestEpoch !== historyEpoch.current) return;
      if (trail?.case_id !== id || !Array.isArray(trail.entries) ||
          !Number.isInteger(trail.revision) || trail.revision !== detail.revision ||
          !Number.isInteger(trail.total) || trail.total < trail.entries.length ||
          trail.entries.some((entry) => !Number.isInteger(entry.revision) ||
            !["created", "claimed", "released", "resolved", "migration_requeued"].includes(entry.action) ||
            typeof entry.occurred_at !== "string")) {
        throw new Error("Состояние обращения изменилось или история некорректна. Повторите поиск.");
      }
      setLookupCase(detail);
      setHistory(trail);
    } catch (reason) {
      if (generation !== epoch.current || requestEpoch !== historyEpoch.current) return;
      if (reason.httpStatus === 401 || reason.httpStatus === 403) {
        logout();
        setError("Доступ оператора отозван. Повторите вход.");
      } else {
        setHistoryError({ caseId: id, message: "Не удалось получить обращение: " + reason.message });
      }
    } finally {
      if (generation === epoch.current && requestEpoch === historyEpoch.current) setHistoryBusy("");
    }
  };

  const publishPending = value => { pending.current=value; setPendingTransition(value); };
  const transition = async (item, action, replay = false) => {
    if (!session || busy || transitioning.current) return;
    if (!replay && (!queueVerified || pending.current)) return;
    const generation = epoch.current;
    const signature = [item.id, item.revision, action].join(":");
    const frozen=replay?pending.current:Object.freeze({signature,key:"support-op-"+crypto.randomUUID(),
      item:Object.freeze({id:item.id,revision:item.revision,summary:item.summary}),action});
    if(!frozen||frozen.signature!==signature||frozen.conflict)return;
    publishPending(frozen);transitioning.current=true;
    setBusy(signature);setQueueVerified(false);
    setDiagnosticState((old) => ({ ...old, [item.id]: null }));
    setDiagnosticReceipt((old) => ({ ...old, [item.id]: null }));
    setError("");setNotice("");
    try {
      const result = await request(session.key,
        "/cases/" + encodeURIComponent(frozen.item.id) + "/" + frozen.action,
        { expected_revision: frozen.item.revision, idempotency_key: frozen.key });
      if (generation !== epoch.current) return;
      const expectedStatus={claim:"claimed",release:"open",resolve:"resolved"}[frozen.action];
      const expectedClaim=frozen.action==="release"?null:session.identity.operator_id;
      if (result?.id !== frozen.item.id || result.tenant_id!==session.identity.tenant_id ||
          result.business_id!==session.identity.business_id || result.status!==expectedStatus ||
          result.revision!==frozen.item.revision+1 || result.claimed_by_operator_user_id!==expectedClaim) {
        throw new Error("Сервер не подтвердил точную исходную операцию.");
      }
      publishPending(null);
      historyEpoch.current += 1;
      setHistory(null);setLookupCase(null);setHistoryBusy("");setHistoryError(null);
      setCases(existing => result.status==="resolved"?existing.filter(row=>row.id!==result.id):existing.map(row=>row.id===result.id?result:row));
      setNotice("Изменение подтверждено сервером. Обращение " + result.id + ".");
      try {
        const queue = await request(session.key, "/cases");
        if (generation === epoch.current && Array.isArray(queue.cases)) {setCases(queue.cases);setQueueVerified(true);}
      } catch (reason) {
        if (generation !== epoch.current) return;
        if(reason.httpStatus===401||reason.httpStatus===403){logout();setError("Доступ оператора отозван. Повторите вход.");}
        else setNotice("Операция подтверждена. Общую очередь можно обновить позже.");
      }
    } catch (reason) {
      if (generation !== epoch.current) return;
      if (reason.httpStatus === 401 || reason.httpStatus === 403) {
        logout();setError("Доступ оператора отозван. Повторите вход.");
      } else if (reason.httpStatus === 409) {
        // A later canonical revision cannot acknowledge this exact action.
        publishPending(Object.freeze({...frozen,conflict:true}));
        setError("Конфликт состояния. Исходная операция не подтверждена; сверяйте историю перед новым действием.");
      } else {
        setError("Статус операции неизвестен: " + reason.message + ". Повтор того же действия сохранит прежний ключ.");
      }
    } finally {
      if (generation === epoch.current) {transitioning.current=false;setBusy("");}
    }
  };
  const abandonTransition=()=>{
    if(!pending.current||busy||transitioning.current||!window.confirm("Не повторять исходную операцию? Её результат остаётся неизвестным; проверьте историю."))return;
    publishPending(null);setError("");setNotice("Исходная операция не подтверждена. Обновите очередь и проверьте историю перед новым действием.");setQueueVerified(false);
  };

  const diagnostics = async (item, action) => {
    if (!session || busy || !item || item.status !== "claimed" ||
        item.claimed_by_operator_user_id !== session.identity.operator_id) return;
    const generation = epoch.current;
    setError("");
    setNotice("");
    setBusy("diagnostics:" + item.id);
    setDiagnosticReceipt((old) => ({ ...old, [item.id]: null }));
    try {
      if (action === "status") {
        const state = await request(session.key, "/cases/" + encodeURIComponent(item.id) + "/access");
        if (generation !== epoch.current) return;
        if (state?.case_id !== item.id || typeof state.active !== "boolean" ||
            (state.active && (!state.grant_id || !Number.isSafeInteger(state.expires_at_ms) ||
              state.expires_at_ms <= Date.now()))) {
          throw new Error("Сервер не подтвердил доступ.");
        }
        setDiagnosticState((old) => ({ ...old, [item.id]: state }));
        setDiagnosticReceipt((old) => ({ ...old, [item.id]: null }));
      } else {
        const state = diagnosticState[item.id];
        if (!state?.active || !state.grant_id || state.expires_at_ms <= Date.now()) {
          throw new Error("Владелец ещё не разрешил диагностику.");
        }
        const signature = [item.id, item.revision, state.grant_id, action].join(":");
        if (diagnosticPending.current?.signature !== signature) {
          diagnosticPending.current = { signature, key: "support-diagnostic-" + crypto.randomUUID() };
        }
        if (action === "revoke") {
          const ended = await request(session.key,
            "/cases/" + encodeURIComponent(item.id) + "/revoke-access",
            { grant_id: state.grant_id, idempotency_key: diagnosticPending.current.key });
          if (generation !== epoch.current) return;
          if (ended?.case_id !== item.id || ended?.grant_id !== state.grant_id ||
              ended.active !== false || ended.reason !== "revoked") {
            throw new Error("Прекращение доступа не подтверждено.");
          }
          diagnosticPending.current = null;
          setDiagnosticState((old) => ({ ...old, [item.id]: ended }));
          setDiagnosticReceipt((old) => ({ ...old, [item.id]: null }));
          setNotice("Диагностический доступ прекращён. Обращение осталось в работе.");
          return;
        }
        const receipt = await request(session.key,
          "/cases/" + encodeURIComponent(item.id) + "/diagnostics",
          { idempotency_key: diagnosticPending.current.key });
        if (generation !== epoch.current) return;
        if (receipt?.case_id !== item.id || receipt?.grant_id !== state.grant_id ||
            receipt?.window_hours !== 24 || state.expires_at_ms <= Date.now() ||
            !receipt.counts || ["messages", "payments", "programs", "support"]
              .some((key) => !Number.isSafeInteger(receipt.counts[key]) || receipt.counts[key] < 0)) {
          throw new Error("Диагностический результат не подтверждён.");
        }
        diagnosticPending.current = null;
        setDiagnosticReceipt((old) => ({ ...old, [item.id]: receipt }));
        setNotice("Просмотр агрегированных данных записан в аудите " + PUBLIC_BRAND + ".");
      }
    } catch (reason) {
      if (generation !== epoch.current) return;
      if (reason.httpStatus === 401) logout();
      else {
        setDiagnosticState((old) => ({ ...old, [item.id]: null }));
        setDiagnosticReceipt((old) => ({ ...old, [item.id]: null }));
      }
      setError("Диагностика недоступна: " + reason.message);
    } finally {
      if (generation === epoch.current) setBusy("");
    }
  };

  if (!session) {
    return (
      <main className="onboarding-shell">
        <section className="panel" aria-labelledby="support-console-title">
          <p className="eyebrow">{PUBLIC_BRAND} · оператор</p>
          <h1 id="support-console-title">Очередь обращений</h1>
          <p className="muted-text">Нужен отдельный выданный администратором ключ роли SUPPORT с правом support_case_manage, привязанный к одному бизнесу. Ключ владельца не подходит.</p>
          {error ? <p className="error-box inline-error" role="alert">{error}</p> : null}
          <form onSubmit={authenticate}>
            <label>Ключ доступа оператора
              <input type="password" autoComplete="off" spellCheck={false} value={credential}
                onChange={(event) => setCredential(event.target.value)} />
            </label>
            <button className="primary" type="submit" disabled={!credential.trim() || Boolean(busy)}>
              {busy ? "Проверяем доступ…" : "Войти в поддержку"}
            </button>
          </form>
          <p className="muted-text">Ключ остаётся только в памяти открытой вкладки. После обновления страницы потребуется новый вход.</p>
        </section>
      </main>
    );
  }

  const operatorId = session.identity.operator_id;
  return (
    <main className="onboarding-shell">
      <section className="panel" aria-labelledby="support-console-title">
        <div className="panel-title-row">
          <div>
            <p className="eyebrow">{PUBLIC_BRAND} · поддержка</p>
            <h1 id="support-console-title">Очередь обращений</h1>
            <p className="muted-text">Бизнес: {session.identity.business_id} · Оператор: {operatorId}</p>
          </div>
          <button type="button" className="ghost" onClick={logout}>Выйти</button>
        </div>
        <button type="button" className="ghost" onClick={refresh} disabled={Boolean(busy)}>Обновить очередь</button>
        <form onSubmit={searchHistory} aria-label="Поиск истории обращения">
          <label>Номер обращения
            <input type="text" autoComplete="off" spellCheck={false}
              placeholder="UUID обращения" value={lookupId}
              disabled={Boolean(busy) || Boolean(historyBusy)}
              onChange={(event) => {
                setLookupId(event.target.value);
                setHistoryError(null);
              }} />
          </label>
          <button type="submit" className="ghost" disabled={Boolean(busy) || Boolean(historyBusy) || !lookupId.trim()}>
            {historyBusy && historyBusy === lookupId.trim().toLowerCase() ? "Ищем историю…" : "Найти историю"}
          </button>
        </form>
        {historyError?.caseId === lookupId.trim().toLowerCase() ? <p role="alert">{historyError.message}</p> : null}
        {history && !cases.some((item) => item.id === history.case_id) ? (
          <section aria-label="Результат поиска истории">
            <p>Обращение {history.case_id} · Версия: {history.revision}</p>
            {lookupCase?.id === history.case_id ? (
              <>
                <strong>{lookupCase.category} · {lookupCase.status}</strong>
                <p>{lookupCase.summary}</p>
              </>
            ) : null}
            <SupportCaseHistory history={history} />
          </section>
        ) : null}
        {error ? <p className="error-box inline-error" role="alert">{error}</p> : null}
        {notice ? <p role="status">{notice}</p> : null}
        {pendingTransition && <section aria-label="Сверка исходного действия оператора">
          <p>Обращение {pendingTransition.item.id} · {pendingTransition.item.summary} · исходная версия {pendingTransition.item.revision}</p>
          <p>Только точный повтор исходной операции с прежним ключом. Обновление очереди не является подтверждением её результата.</p>
          <button type="button" className="ghost" disabled={Boolean(busy)||!!pendingTransition.conflict} onClick={()=>void transition(pendingTransition.item,pendingTransition.action,true)}>Повторить исходное действие</button>
          <button type="button" className="ghost" disabled={Boolean(busy)} onClick={abandonTransition}>Не повторять исходное действие</button>
        </section>}
        {!cases.length ? <p className="muted-text">В очереди нет открытых обращений.</p> : (
          <ul>
            {cases.map((item) => {
              const mine = item.status === "claimed" && item.claimed_by_operator_user_id === operatorId;
              return (
                <li key={item.id}>
                  <strong>{item.category} · {item.status === "open" ? "Открыто" : item.status === "claimed" ? "В работе" : "Решено"}</strong>
                  <p>{item.summary}</p>
                  <small>{item.id} · Версия: {item.revision} · {item.updated_at}</small>
                  {item.status === "claimed" && !mine ? <p className="muted-text">Взято другим оператором.</p> : null}
                  {mine ? (
                    <div aria-label={"Диагностика обращения " + item.id}>
                      <button type="button" className="ghost" disabled={Boolean(busy)}
                        onClick={() => void diagnostics(item, "status")}>
                        Проверить согласие владельца
                      </button>
                      {diagnosticState[item.id] ? (
                        <p>Согласие: {diagnosticState[item.id].active ? "действует" : "отсутствует"}.</p>
                      ) : null}
                      {diagnosticState[item.id]?.active ? (
                        <>
                        <button type="button" className="ghost" disabled={Boolean(busy)}
                          onClick={() => void diagnostics(item, "view")}>
                          Просмотреть ограниченную диагностику
                        </button>
                        <button type="button" className="ghost" disabled={Boolean(busy)}
                          onClick={() => void diagnostics(item, "revoke")}>
                          Прекратить диагностический доступ
                        </button>
                        </>
                      ) : null}
                      {diagnosticState[item.id]?.active &&
                        diagnosticReceipt[item.id]?.grant_id === diagnosticState[item.id]?.grant_id &&
                        diagnosticReceipt[item.id] ? (
                        <p>За последние 24 часа: сообщения — {diagnosticReceipt[item.id].counts.messages},
                          платежи — {diagnosticReceipt[item.id].counts.payments},
                          программы — {diagnosticReceipt[item.id].counts.programs},
                          обращения — {diagnosticReceipt[item.id].counts.support}.</p>
                      ) : null}
                    </div>
                  ) : null}
                  <div className="panel-title-row">
                    {item.status === "open" ? (
                      <button type="button" className="primary" disabled={Boolean(busy)||!queueVerified||!!pendingTransition}
                        onClick={() => transition(item, "claim")}>Взять в работу</button>
                    ) : null}
                    {mine ? (
                      <>
                        <button type="button" className="ghost" disabled={Boolean(busy)||!queueVerified||!!pendingTransition}
                          onClick={() => transition(item, "release")}>Освободить</button>
                        <button type="button" className="primary" disabled={Boolean(busy)||!queueVerified||!!pendingTransition}
                          onClick={() => transition(item, "resolve")}>Закрыть обращение</button>
                      </>
                    ) : null}
                  </div>
                  <button type="button" className="ghost"
                    disabled={Boolean(busy) || Boolean(historyBusy)}
                    onClick={() => toggleHistory(item)}>
                    {historyBusy === item.id ? "Загружаем историю…" :
                      history?.case_id === item.id ? "Скрыть историю" : "Показать историю"}
                  </button>
                  {historyError?.caseId === item.id ? <p role="alert">{historyError.message}</p> : null}
                  {history?.case_id === item.id ? <SupportCaseHistory history={history} /> : null}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </main>
  );
}
