import { useEffect, useRef, useState } from "react";

const names = { draft: "Черновик", scheduled: "Запланирована", cancelled: "Отменена", published: "Отмечена владельцем", failed: "Ошибка", retired: "В архиве" };
const channels = { telegram: "Telegram", vk: "ВКонтакте", max: "MAX", other: "Другой канал" };

export function PublicationCalendarWorkspace({ baseApi, apiKey, tenantId, businessId, getJson }) {
  const [snapshot, setSnapshot] = useState(null), [page, setPage] = useState(0);
  const [message, setMessage] = useState(""), [selected, setSelected] = useState("");
  const epoch = useRef(0);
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
    setSnapshot(null); setSelected(""); setMessage("");
    if (apiKey) reload(page, version);
    return () => { epoch.current++; };
  }, [apiKey, baseApi, tenantId, businessId, page]);
  const stamp = ms => ms ? new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short", timeZone: view?.business_timezone || "UTC" }).format(ms) : "—";
  if (!apiKey) return null;
  return <section className="panel" aria-labelledby="publication-calendar">
    <h2 id="publication-calendar">Календарь публикаций</h2>
    <p>История и расписание, только чтение. Внешняя отправка не подтверждается отметкой владельца.</p>
    {message && <p role="status">{message}</p>}
    <button className="ghost" onClick={() => reload(page, ++epoch.current)}>Обновить календарь</button>
    {view && <>
      <p>Часовой пояс: {view.business_timezone}. Пора опубликовать: {view.due}</p>
      <p>Для изменения расписания откройте меню публикаций в боте командой <code>/posts</code>.</p>
      <ul>{view.publications.map(row => <li key={row.pub_id}>
        <button className="ghost" onClick={() => setSelected(row.pub_id)}>{row.title} — {channels[row.channel]} · {names[row.status]} · {stamp(row.scheduled_ms || row.published_ms || row.created_ms)}</button>
      </li>)}</ul>
      <button disabled={!page} onClick={() => setPage(page - 1)}>Назад</button>
      <button disabled={!view.has_next} onClick={() => setPage(page + 1)}>Далее</button>
      {item && <article>
        <h3>{item.title}</h3><p style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere"}}>{item.body}</p>
        <p>{names[item.status]} · {stamp(item.scheduled_ms)}</p>
        {item.failure_reason && <p>{item.failure_reason}</p>}
      </article>}
    </>}
  </section>;
}
