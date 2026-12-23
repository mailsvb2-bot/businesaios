import { useRef, useState } from "react";

// Operator-only read surface. Server determines scope from every credential;
// query text and credentials stay out of URLs and browser persistence.
export function PlatformDirectoryConsole({ apiBase }) {
  const [key, setKey] = useState("");
  const [kind, setKind] = useState("business_name");
  const [query, setQuery] = useState("");
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const pending = useRef(null);
  const reset = () => {
    generation.current++;
    pending.current?.abort();
    pending.current = null;
    setResult(null);
    setError("");
    setBusy(false);
  };
  const logout = () => { reset(); setKey(""); setQuery(""); };
  const submit = async (event) => {
    event.preventDefault();
    reset();
    if (!key.trim() || !query.trim()) return setError("Введите ключ оператора и запрос.");
    const version = generation.current;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    try {
      const response = await fetch(apiBase.replace(/\/$/, "") + "/control-plane/admin/directory", {
        method: "POST", headers: { "X-API-Key": key.trim(), "Content-Type": "application/json" },
        credentials: "omit", cache: "no-store", signal: controller.signal,
        body: JSON.stringify({ query_kind: kind, query: query.trim(), limit: 20 })
      });
      if (version !== generation.current) return;
      if (response.status === 401 || response.status === 403) {
        setKey("");
        throw new Error("Доступ к справочнику не подтверждён.");
      }
      if (!response.ok) throw new Error(response.status === 422 ? "Уточните запрос." : "Справочник временно недоступен.");
      const data = await response.json();
      if (version !== generation.current) return;
      if (data.scope !== "registered_active_tenants" || !data.audit_id || !Array.isArray(data.matches) || data.matches.length > 20) {
        throw new Error("Сервер не подтвердил результаты поиска.");
      }
      setResult(data);
    } catch (failure) {
      if (version === generation.current) setError(failure.message || "Справочник временно недоступен.");
    } finally {
      if (version === generation.current) { setBusy(false); pending.current = null; }
    }
  };
  const status = { active: "Действующая", archived: "Архивная", unconfirmed: "Не подтверждена" };
  const membership = { active: "Действующие роли", revoked: "Роли отозваны", onboarding_association: "Только связь из регистрации" };
  return <main className="workspace-card">
    <h1>Справочник организаций</h1>
    <p>Только для уполномоченного оператора. Поиск не предоставляет доступ к организациям.</p>
    <form onSubmit={submit}>
      <label>Ключ доступа оператора<input type="password" autoComplete="off" value={key} onChange={(e) => { reset(); setKey(e.target.value); }} /></label>
      <label>Тип поиска<select value={kind} onChange={(e) => { reset(); setKind(e.target.value); }}>
        <option value="business_name">Часть названия</option><option value="business_id">Идентификатор бизнеса</option><option value="user_id">Идентификатор пользователя</option>
      </select></label>
      <label>Запрос<input value={query} maxLength={160} autoComplete="off" onChange={(e) => { reset(); setQuery(e.target.value); }} /></label>
      <button type="submit" disabled={busy}>{busy ? "Поиск…" : "Найти"}</button>
      <button type="button" onClick={logout}>Очистить доступ</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {result && <section aria-label="Результаты поиска">
      <p>Проверено среди зарегистрированных активных арендаторов. Аудит: {result.audit_id}</p>
      {result.truncated && <p>Показаны первые 20 совпадений; уточните запрос.</p>}
      {!result.matches.length && <p>Совпадений нет.</p>}
      {result.matches.map((item) => <article key={item.tenant_id + "/" + item.business_id}>
        <h2>{item.business_name || "Без подтверждённого названия"}</h2>
        <p>Бизнес: {item.business_id} · Организация: {status[item.business_status] || "Не подтверждена"}</p>
        <p>Арендатор: {item.tenant_id} · Активные назначения участников: {item.active_member_count ?? "—"} · Владельцев/администраторов: {item.active_owner_count ?? "—"}</p>
        {item.matched_user_id && <p>{membership[item.matched_membership_status] || "Связь не подтверждена"} · {(item.matched_roles || []).join(", ") || "Нет действующих ролей"}</p>}
      </article>)}
    </section>}
  </main>;
}
