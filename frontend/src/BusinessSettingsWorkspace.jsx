import { useEffect, useRef, useState } from "react";

const TIMEZONES = [
  ["Europe/Moscow", "Москва"], ["Europe/Kaliningrad", "Калининград"],
  ["Europe/Samara", "Самара"], ["Asia/Yekaterinburg", "Екатеринбург"],
  ["Asia/Omsk", "Омск"], ["Asia/Novosibirsk", "Новосибирск"],
  ["Asia/Krasnoyarsk", "Красноярск"], ["Asia/Irkutsk", "Иркутск"],
  ["Asia/Yakutsk", "Якутск"], ["Asia/Vladivostok", "Владивосток"],
  ["Europe/Berlin", "Берлин"], ["Europe/London", "Лондон"],
  ["Asia/Dubai", "Дубай"], ["Asia/Tbilisi", "Тбилиси"],
  ["UTC", "UTC"],
];

const LEVELS = { info: "все", warn: "важные", critical: "критичные" };

// P1-25/26: requisites live in the one OrganizationRegistry shared with Telegram.
function OrganizationCard({ settings, apiBase, apiKey, postJson, onSaved }) {
  const card = settings.organization || null;
  const [orgName, setOrgName] = useState(card?.name || "");
  const [orgType, setOrgType] = useState(card?.organization_type || "");
  const [state, setState] = useState("");
  const key = useRef(null);
  const sending = useRef(false);
  useEffect(() => { setOrgName(card?.name || ""); setOrgType(card?.organization_type || ""); }, [card?.updated_at_ms]);
  const save = async (event) => {
    event.preventDefault();
    if (sending.current || !orgName.trim()) return;
    sending.current = true;
    setState("Сохраняем…");
    const payload = { name: orgName.trim(), organization_type: orgType.trim() };
    if (card) payload.expected_updated_at_ms = card.updated_at_ms;
    const signature = JSON.stringify(payload);
    if (!key.current || key.current.signature !== signature) {
      const nonce = new Uint8Array(16);
      crypto.getRandomValues(nonce);
      key.current = { signature, value: "org-" + Array.from(nonce, (v) => v.toString(16).padStart(2, "0")).join("") };
    }
    try {
      const result = await postJson(apiBase.replace(/\/$/, "") + "/business-workspace/organization", payload,
        { "X-API-Key": apiKey, "X-Idempotency-Key": key.current.value });
      key.current = null;
      setState("Реквизиты сохранены в реестре организации.");
      onSaved?.(result);
    } catch (reason) {
      setState(reason.httpStatus === 409 ? "Карточку изменили (например, в Telegram). Обновите данные." : "Не сохранено: " + reason.message);
    } finally { sending.current = false; }
  };
  return (
    <form onSubmit={save} aria-label="Реквизиты организации">
      <h3>Организация (общая с Telegram)</h3>
      {settings.organization_error ? <p role="alert" className="error-box inline-error">Найдено несколько карточек организации — выберите основную в Telegram.</p> : null}
      <p className="muted-text">ID бизнеса: {settings.business_id}{card ? ` · статус: ${card.status}` : " · карточка ещё не создана"}</p>
      <label>Название организации
        <input value={orgName} maxLength={300} onChange={(e) => { setOrgName(e.target.value); key.current = null; }} required />
      </label>
      <label>Тип организации
        <input value={orgType} maxLength={100} onChange={(e) => { setOrgType(e.target.value); key.current = null; }} />
      </label>
      <button type="submit" className="primary" onClick={save} disabled={!orgName.trim()}>Сохранить реквизиты</button>
      {state ? <p role="status">{state}</p> : null}
    </form>
  );
}

function CanonicalParameters({ settings }) {
  const ops = Object.entries(settings.operational_settings || {});
  const legacy = Object.entries(settings.legacy_tenant_operational_settings || {});
  const alerts = settings.notifications || [];
  return (
    <div className="canonical-parameters">
      <h3>Уведомления</h3>
      {alerts.length ? <ul>{alerts.map((row) => <li key={row.recipient_user_id + row.channel}>
        {row.channel} {row.recipient_user_id}: {row.enabled ? "включены" : "выключены"}, {LEVELS[row.min_level] || row.min_level}</li>)}</ul>
        : <p className="muted-text">Получатели служебных оповещений не настроены.</p>}
      <p className="muted-text">Меняются в Telegram: Настройки → Уведомления (подтверждённое действие).</p>
      <h3>Доступы</h3>
      <p className="muted-text">Сотрудников с ролями или доступами: {settings.permissions?.members ?? 0}. Управление — в разделе «Команда и роли».</p>
      <h3>Подключённые каналы</h3>
      <p className="muted-text">Статус каналов и подключение — в разделе «Интеграции» этого кабинета.</p>
      <h3>Операционные настройки</h3>
      {ops.length ? <ul>{ops.map(([k, v]) => <li key={k}><code>{k}</code> = {v}</li>)}</ul>
        : <p className="muted-text">Операционных настроек пока нет.</p>}
      {legacy.length > 0 && <><h3>Исторические настройки организации</h3><p className="muted-text">Не привязаны к этому бизнесу и не подтверждают его текущую конфигурацию.</p><ul>{legacy.map(([k,v]) => <li key={k}><code>{k}</code> = {v}</li>)}</ul></>}
    </div>
  );
}

export function BusinessSettingsWorkspace(props) {
  return <ScopedBusinessSettingsWorkspace key={JSON.stringify([props.apiBase,props.apiKey,props.tenantId,props.businessId])} {...props}/>;
}
function ScopedBusinessSettingsWorkspace({ apiBase, apiKey, tenantId, businessId, getJson, postJson, onSaved }) {
  const [settings, setSettings] = useState(null);
  const [name, setName] = useState("");
  const [activity, setActivity] = useState("");
  const [timezone, setTimezone] = useState("Europe/Moscow");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const pending = useRef(null);
  const [awaitingReadback, setAwaitingReadback] = useState(false);
  const [canAbandon, setCanAbandon] = useState(false);
  // One native form submission path for mouse, touch and keyboard.
  // The ref fences duplicate requests before React commits the busy state.
  const submitting = useRef(false);
  const generation = useRef(0);
  const url = apiBase.replace(/\/$/, "") + "/business-workspace/settings";
  const headers = apiKey ? { "X-API-Key": apiKey } : {};

  const validateView = (value) => {
    if (value?.tenant_id !== tenantId || value.business_id !== businessId ||
        !Number.isSafeInteger(value.revision) || value.revision < 0 ||
        ![value.business_name,value.activity_description,value.timezone_name].every(v => typeof v === "string")) {
      throw new Error("Некорректное подтверждение настроек бизнеса");
    }
    return value;
  };
  const apply = (value) => {
    validateView(value);
    setSettings(value);
    setName(value.business_name || "");
    setActivity(value.activity_description || "");
    setTimezone(value.timezone_name || "Europe/Moscow");
  };

  useEffect(() => {
    const seq = ++generation.current;
    if (!apiKey) return;
    getJson(url, headers).then((result) => {
      if (seq === generation.current) apply(result);
    }).catch((reason) => {
      if (seq === generation.current) setError("Не удалось загрузить настройки: " + reason.message);
    });
    return () => { generation.current += 1; };
  }, [url, apiKey, getJson]);

  const refresh = async () => {
    if (!apiKey || busy || pending.current || submitting.current) return;
    const seq = ++generation.current;
    setBusy("refresh");
    setError("");
    try {
      const result = await getJson(url, headers);
      if (seq !== generation.current) return;
      apply(result);
      pending.current = null;
      setNotice("Настройки получены из кабинета бизнеса.");
    } catch (reason) {
      if (seq === generation.current) setError("Не удалось обновить настройки: " + reason.message);
    } finally {
      if (seq === generation.current) setBusy("");
    }
  };

  // The write receipt is not the full settings projection. Always recover
  // the exact current owner view via its existing read endpoint.
  const matchesAttempt = (value, attempt) => value.revision > attempt.payload.expected_revision &&
    ["business_name","activity_description","timezone_name"].every(k => value[k] === attempt.payload[k]);
  const settle = async (attempt, seq, abandon = false) => {
    try {
      const current = validateView(await getJson(url, headers));
      if (seq !== generation.current) return;
      if (attempt.requiresProjection && current.projection_source !== attempt.requiresProjection)
        throw new Error("Полная проекция настроек недоступна");
      const baseline = current.revision === attempt.payload.expected_revision;
      if (current.revision < attempt.payload.expected_revision ||
          (baseline && (!abandon || attempt.acknowledged))) {
        setCanAbandon(baseline && !attempt.acknowledged);
        throw new Error("Сохранение ещё не подтверждено новой версией");
      }
      pending.current = null;
      setCanAbandon(false);
      setAwaitingReadback(false);
      apply(current);
      onSaved?.(current);
      if (matchesAttempt(current, attempt)) {
        setNotice(attempt.acknowledged ? "Настройки сохранены." : "Точные настройки подтверждены повторным чтением.");
        setError("");
      } else if (abandon) {
        setNotice("Команда не повторялась. Показаны текущие настройки.");
        setError("");
      } else {
        setNotice("");
        setError("Сохранение не подтверждено текущими данными. Показаны фактические настройки; проверьте их перед следующим изменением.");
      }
    } catch (reason) {
      if (seq === generation.current) {
        setAwaitingReadback(true);
        setError("Актуальные настройки пока не подтверждены. Проверьте сохранённые настройки без повторной записи.");
      }
    }
  };

  const recheck = async (abandon = false) => {
    if (!pending.current || busy || submitting.current ||
        (abandon && (!canAbandon || !window.confirm("Не повторять команду и загрузить текущие настройки? Исходный результат остаётся неизвестным.")))) return;
    submitting.current = true;
    setCanAbandon(false);
    const seq = generation.current;
    setBusy("readback");
    setError("");
    try { await settle(pending.current, seq, abandon); }
    finally { submitting.current = false; if (seq === generation.current) setBusy(""); }
  };

  const save = async (event) => {
    event.preventDefault();
    if (!apiKey || busy || submitting.current || pending.current || !settings || !name.trim()) return;
    submitting.current = true;
    const seq = generation.current;
    setBusy("save");
    setCanAbandon(false);
    setError("");
    setNotice("");
    const payload = {
      business_name: name.trim(), activity_description: activity.trim(),
      timezone_name: timezone, expected_revision: settings.revision,
      ...(settings.name_source === "application.organization.registry" &&
        Number.isInteger(settings.organization_updated_at_ms)
        ? { expected_organization_updated_at_ms: settings.organization_updated_at_ms } : {}),
    };
    const nonce = new Uint8Array(16);
    crypto.getRandomValues(nonce);
    const attempt = {
      payload, key: "settings-" + Array.from(nonce, (v) => v.toString(16).padStart(2, "0")).join(""),
      requiresProjection: settings.projection_source, acknowledged: false,
    };
    pending.current = attempt;
    try {
      try {
        const result = await postJson(url, payload, {
          ...headers, "X-Idempotency-Key": attempt.key,
        });
        if (seq !== generation.current) return;
        attempt.acknowledged = result?.tenant_id === tenantId && result.business_id === businessId &&
          result.revision === payload.expected_revision + 1 && matchesAttempt(result, attempt);
      } catch (reason) {
        if (seq !== generation.current) return;
        if (reason?.httpStatus >= 400 && reason.httpStatus < 500 && reason.httpStatus !== 408) {
          pending.current = null;
          setError(reason.httpStatus === 409
            ? "Настройки изменились в другой вкладке. Обновите данные перед сохранением."
            : "Настройки не сохранены: " + reason.message);
          return;
        }
      }
      await settle(attempt, seq);
    } finally {
      submitting.current = false;
      if (seq === generation.current) setBusy("");
    }
  };

  const zoneOptions = [...TIMEZONES];
  const knownZones = new Set(zoneOptions.map(([id]) => id));
  // The donor cockpit allowed every IANA zone, not only the short Russian list.
  const allZones = typeof Intl.supportedValuesOf === "function"
    ? Intl.supportedValuesOf("timeZone") : [];
  for (const zone of allZones) {
    if (!knownZones.has(zone)) {
      zoneOptions.push([zone, zone.replaceAll("_", " ")]);
      knownZones.add(zone);
    }
  }
  if (timezone && !knownZones.has(timezone)) zoneOptions.push([timezone, timezone]);

  return (
    <section className="panel" aria-labelledby="business-settings-title">
      <div className="panel-title-row">
        <div><p className="eyebrow">Профиль бизнеса</p><h2 id="business-settings-title">Настройки</h2></div>
        <button type="button" className="ghost" onClick={refresh} disabled={!apiKey || Boolean(busy) || awaitingReadback}>Обновить</button>
      </div>
      <p className="muted-text">Данные относятся только к текущему бизнесу. Изменения подтверждаются сервером.</p>
      {error ? <p role="alert" className="error-box inline-error">{error}</p> : null}
      {notice ? <p role="status">{notice}</p> : null}
      {awaitingReadback && <button type="button" className="ghost" disabled={Boolean(busy)} onClick={()=>void recheck()}>Проверить сохранённые настройки</button>}
      {awaitingReadback && canAbandon && <button type="button" className="ghost" disabled={Boolean(busy)} onClick={()=>void recheck(true)}>Загрузить текущие настройки без повтора</button>}
      {!settings ? <p className="muted-text">Загружаем настройки…</p> : (
        <form onSubmit={save}>
          <label>Название бизнеса
            <input value={name} maxLength={200} disabled={Boolean(busy) || awaitingReadback}
              onChange={(event) => { setName(event.target.value); }} required />
          </label>
          <label>Описание деятельности
            <textarea value={activity} maxLength={2000} rows={3} disabled={Boolean(busy) || awaitingReadback}
              onChange={(event) => { setActivity(event.target.value); }} />
          </label>
          <label>Часовой пояс
            <select value={timezone} disabled={Boolean(busy) || awaitingReadback} onChange={(event) => { setTimezone(event.target.value); }}>
              {zoneOptions.map(([id, title]) => <option value={id} key={id}>{title}</option>)}
            </select>
          </label>
          {/* Explicit click handling avoids WebKit native submit gaps; onSubmit retains Enter-key access.
              Both events share save() and its synchronous submitting ref for at-most-once dispatch. */}
          <button type="submit" className="primary" onClick={save} disabled={!apiKey || Boolean(busy) || awaitingReadback || !name.trim()}>
            {busy === "save" ? "Сохраняем…" : "Сохранить настройки"}
          </button>
        </form>
      )}
      {settings && settings.projection_source && !awaitingReadback && busy !== "save" && busy !== "readback" ? (
        <>
          <OrganizationCard settings={settings} apiBase={apiBase} apiKey={apiKey} postJson={postJson} onSaved={() => refresh()} />
          <CanonicalParameters settings={settings} />
        </>
      ) : null}
    </section>
  );
}
