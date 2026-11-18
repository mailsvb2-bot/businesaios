import { useCallback, useEffect, useRef, useState } from "react";

// Owner control sections (P1-27, 29, 32, 35, 36). Each one reads a default-OFF
// backend view; when the flag is off (404) the section is simply not shown.
// Nothing here decides or executes on its own: changes go through the existing
// canonical endpoints (action pipeline, approvals API).

function newKey(prefix) {
  const nonce = new Uint8Array(16);
  crypto.getRandomValues(nonce);
  return prefix + "-" + Array.from(nonce, (v) => v.toString(16).padStart(2, "0")).join("");
}

function useGatedView(url, headers, getJson) {
  const [view, setView] = useState(null);
  const [error, setError] = useState("");
  const reload = useCallback(async () => {
    try {
      setView(await getJson(url, headers));
      setError("");
    } catch (reason) {
      setView(null);
      if (reason.httpStatus !== 404) setError("Не удалось загрузить: " + reason.message);
    }
  }, [url, headers, getJson]);
  useEffect(() => { if (headers["X-API-Key"]) reload(); }, [reload, headers]);
  return [view, error, reload];
}

function TeamSection({ baseApi, headers, getJson, postJson }) {
  const [view, error, reload] = useGatedView(`${baseApi}/business-workspace/team`, headers, getJson);
  const [target, setTarget] = useState("");
  const [role, setRole] = useState("operator");
  const [result, setResult] = useState("");
  const pending = useRef(null);
  const sending = useRef(false);
  if (!view && !error) return null;
  const change = async (userId, roleName, enabled) => {
    if (sending.current || !/^\d+$/.test(String(userId))) { setResult("Укажите числовой ID сотрудника."); return; }
    sending.current = true;
    const signature = `${userId}:${roleName}:${enabled}`;
    if (!pending.current || pending.current.signature !== signature) pending.current = { signature, key: newKey("role") };
    try {
      const outcome = await postJson(`${baseApi}${view.change_endpoint}`, {
        action_type: view.change_actions.role,
        payload: { admin_id: view.actor_id, target_user_id: String(userId), role: roleName, enabled },
      }, { ...headers, "X-Idempotency-Key": pending.current.key, "X-Action-ID": pending.current.key });
      const status = String(outcome?.status || "").toLowerCase();
      setResult(status === "ok" ? "Готово: роль изменена." : `Отправлено на подтверждение или отклонено: ${outcome?.reason || status}`);
      pending.current = null;
      await reload();
    } catch (reason) {
      setResult("Результат неизвестен: " + reason.message + ". Повтор использует тот же ключ операции.");
    } finally { sending.current = false; }
  };
  return (
    <section className="panel" aria-labelledby="team-roles-title">
      <div className="panel-title-row"><div><p className="eyebrow">Доступы</p><h2 id="team-roles-title">Команда и роли</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : null}
      {view ? <>
        <p className="muted-text">Изменения проходят через единый контур действий и требуют подтверждения.</p>
        {view.staff.length ? <ul className="staff-cards">{view.staff.map((row) => (
          <li key={row.user_id}><strong>{row.user_id}</strong> — {row.effective_role}
            <div className="muted-text">Права: {row.permissions.join(", ")}</div>
            {row.roles.map((r) => <button type="button" key={r} className="ghost" onClick={() => change(row.user_id, r, false)}>Отозвать «{r}»</button>)}
          </li>))}</ul> : <p className="muted-text">Сотрудников с ролями пока нет.</p>}
        <form onSubmit={(e) => { e.preventDefault(); change(target.trim(), role, true); }}>
          <label>ID сотрудника (Telegram)<input value={target} inputMode="numeric" onChange={(e) => setTarget(e.target.value)} /></label>
          <label>Роль<select value={role} onChange={(e) => setRole(e.target.value)}>
            {view.grantable_roles.map((r) => <option key={r} value={r}>{r}</option>)}</select></label>
          <button type="submit" className="primary">Назначить роль</button>
        </form>
        {result ? <p role="status">{result}</p> : null}
      </> : null}
    </section>
  );
}

const CHANGE_STATUS = { applied: "применено", rejected: "отклонено", pending: "ждёт подтверждения" };

function TariffHistorySection({ baseApi, headers, getJson }) {
  const [view, error, reload] = useGatedView(`${baseApi}/business-workspace/tariff-history`, headers, getJson);
  if (!view && !error) return null;
  return (
    <section className="panel" aria-labelledby="tariff-history-title">
      <div className="panel-title-row"><div><p className="eyebrow">Тарифы</p><h2 id="tariff-history-title">История тарифов</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : null}
      {view && view.changes.length ? (
        <table><thead><tr><th>Тариф</th><th>Цена</th><th>Статус</th><th>Автор</th><th>Решение</th><th>Версия</th></tr></thead>
          <tbody>{view.changes.map((r) => (
            <tr key={r.request_id}><td>#{r.plan_id}</td><td>{r.old_price != null ? `${r.old_price} → ` : "→ "}{r.new_price} ₽</td>
              <td>{CHANGE_STATUS[r.status] || r.status}</td><td>{r.requested_by || "—"}</td><td>{r.decided_by || "—"}</td><td>{r.version || "—"}</td></tr>))}
          </tbody></table>
      ) : view ? <p className="muted-text">Изменений цен пока не было.</p> : null}
    </section>
  );
}

const PERIOD_TITLE = { day: "Сегодня", week: "Неделя", month: "Месяц" };
const LLM_ERROR_TITLE = { llm_failed: "Ошибки провайдера", llm_budget_blocked: "Остановлено бюджетом", llm_skipped: "Пропущено (лимиты)", llm_circuit_open: "Провайдер отключён (circuit)" };
const fmt = (n) => (n == null ? "нет данных" : Number(n).toLocaleString("ru-RU"));

function AiBudgetSection({ baseApi, headers, getJson }) {
  const [view, error, reload] = useGatedView(`${baseApi}/business-workspace/ai-budget`, headers, getJson);
  if (!view && !error) return null;
  return (
    <section className="panel" aria-labelledby="ai-budget-title">
      <div className="panel-title-row"><div><p className="eyebrow">ИИ</p><h2 id="ai-budget-title">Расходы и лимиты ИИ</h2></div>
        <button type="button" className="ghost" onClick={reload}>Обновить</button></div>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : null}
      {view ? (<>
        {view.available === false ? <p role="alert" className="error-box inline-error">Часть данных о расходах недоступна — новые запросы к ИИ в этом случае блокируются.</p> : null}
        <table><thead><tr><th>Период</th><th>Израсходовано</th><th>Лимит компании</th><th>Лимит на сотрудника</th><th>Осталось</th></tr></thead>
          <tbody>{(view.periods || []).map((p) => (
            <tr key={p.period}><td>{PERIOD_TITLE[p.period] || p.period}</td><td>{fmt(p.spent_tokens)}{p.used_pct != null ? ` (${p.used_pct}%)` : ""}</td>
              <td>{fmt(p.tenant_cap)}</td><td>{fmt(p.user_cap)}</td><td>{fmt(p.remaining_tokens)}</td></tr>))}
          </tbody></table>
        {(view.periods || []).length < 2 ? <p className="muted-text">Недельный и месячный лимиты не настроены.</p> : null}
        <p className="muted-text">Единица — токены, лимит общий для компании. В резерве (запросы в работе): {fmt(view.reserved_tokens)}. Вызовов сегодня: {fmt(view.calls_today)}.</p>
        <ul>{Object.entries(view.errors_today || {}).map(([k, v]) => <li key={k}>{LLM_ERROR_TITLE[k] || k}: {v}</li>)}</ul>
        {(view.recent_errors || []).length ? (
          <table><thead><tr><th>Когда</th><th>Что</th><th>Провайдер</th><th>Причина</th></tr></thead>
            <tbody>{view.recent_errors.map((e, i) => <tr key={i}><td>{e.at}</td><td>{LLM_ERROR_TITLE[e.type] || e.type}</td><td>{e.provider || "—"}</td><td>{e.reason || "—"}</td></tr>)}</tbody></table>
        ) : null}
      </>) : null}
    </section>
  );
}

export function OwnerControlWorkspace({ baseApi, headers, getJson, postJson }) {
  return (
    <>
      <TeamSection baseApi={baseApi} headers={headers} getJson={getJson} postJson={postJson} />
      <TariffHistorySection baseApi={baseApi} headers={headers} getJson={getJson} />
      <AiBudgetSection baseApi={baseApi} headers={headers} getJson={getJson} />
    </>
  );
}
