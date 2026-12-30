import { useLayoutEffect, useRef, useState } from "react";

const empty = {
  campaign_id: "", headline: "", description: "", brand_context: "",
  campaign_goal: "", kind: "image", formats: ["square", "story"],
};

// P2-46: creative library over generated visuals and creative trials (default OFF).
const CREATIVE_LIBRARY_ENABLED = import.meta.env.VITE_BAI_AD_CREATIVE_LIBRARY === "true";
const TRIAL_STATUS = {
  ready: "Есть победитель, ждёт проверки", insufficient_data: "Данных пока мало", no_clear_winner: "Явного победителя нет",
  not_running: "Тест остановлен", attribution_not_ready: "Нет атрибуции заявок", exploration_floor_reached: "Распределение уже на пределе",
  invalid_evidence: "Данные теста некорректны",
};

export function AdvertisingStudioWorkspace({ apiBase, apiKey, postJson, getJson }) {
  const [library, setLibrary] = useState(null);
  const scope = useRef(0);
  useLayoutEffect(() => { scope.current++; setLibrary(null); setDrafts([]); setBrief(empty); setSceneStatus(""); setError(""); setDownloading(false); setBusy(false); return () => { scope.current++; }; }, [apiBase, apiKey]);
  const [downloading, setDownloading] = useState(false);
  const download = async (item) => {
    if (!apiKey || busy || downloading) return;
    setError(""); setDownloading(true); const current = scope.current;
    try {
      const response = await fetch(apiBase.replace(/\/$/, "") + "/business-workspace/commercial/advertising/creatives/library/" + encodeURIComponent(item.receipt_id) + "/download", {headers: {"X-API-Key": apiKey}, credentials: "include", cache: "no-store"});
      const ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[response.headers.get("content-type")];
      if (!response.ok || !ext) throw new Error("Файл пока недоступен");
      const blob = await response.blob();
      if (!blob.size || blob.size > 10000000) throw new Error("Некорректный файл");
      if (current !== scope.current) return;
      const url = URL.createObjectURL(blob), a = document.createElement("a");
      a.href = url; a.download = "creative-" + item.receipt_id + "." + ext; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (reason) { if (current === scope.current) setError("Не удалось скачать изображение: " + reason.message); }
    finally { if (current === scope.current) setDownloading(false); }
  };
  const loadLibrary = async () => {
    if (!CREATIVE_LIBRARY_ENABLED || !apiKey || !getJson || busy) return;
    setError(""); const current = scope.current;
    try {
      const response = await getJson(apiBase.replace(/\/$/, "") + "/business-workspace/commercial/advertising/creatives/library", { "X-API-Key": apiKey });
      if (response.spend_authorized !== false || !Array.isArray(response.visuals) || !Array.isArray(response.trials)) {
        throw new Error("Сервер не подтвердил режим только чтения");
      }
      if (current === scope.current) setLibrary(response);
    } catch (reason) {
      if (current === scope.current) setError("Не удалось загрузить библиотеку креативов: " + reason.message);
    }
  };
  const [brief, setBrief] = useState(empty);
  const [drafts, setDrafts] = useState([]);
  const [sceneStatus, setSceneStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const change = (field) => (event) => {
    setBrief((current) => ({ ...current, [field]: event.target.value }));
    setDrafts([]);
    setSceneStatus("");
    setError("");
  };
  const prepare = async (event) => {
    event.preventDefault();
    if (!apiKey || busy) return;
    const current = scope.current; setBusy(true);
    setError("");
    setDrafts([]); setSceneStatus("");
    try {
      const response = await postJson(
        apiBase.replace(/\/$/, "") + "/business-workspace/commercial/advertising/creatives/prepare",
        {...brief, use_ai: false}, { "X-API-Key": apiKey },
      );
      if (response.draft_only !== true || response.generation_submitted !== false ||
          response.spend_authorized !== false || !Array.isArray(response.creatives)) {
        throw new Error("Сервер не подтвердил безопасный режим подготовки");
      }
      if (current === scope.current) { setDrafts(response.creatives); setSceneStatus(response.ai_scene_status || ""); }
    } catch (reason) {
      if (current === scope.current) setError("Не удалось подготовить варианты рекламы: " + reason.message);
    } finally {
      if (current === scope.current) setBusy(false);
    }
  };
  return (
    <section className="panel" aria-labelledby="advertising-studio-title">
      <p className="eyebrow">Реклама · творческая мастерская</p>
      <h2 id="advertising-studio-title">Подготовить изображения и видео для рекламы</h2>
      <p className="muted-text">Здесь готовятся черновики для согласования. ИИ-план пока недоступен: подключение и учёт требуют отдельной проверки. Черновики не обращаются к модели и не запускают генерацию медиа или рекламную кампанию.</p>
      <form onSubmit={prepare}>
        <label>Идентификатор кампании<input required maxLength={128} value={brief.campaign_id} onChange={change("campaign_id")} /></label>
        <label>Заголовок<input required maxLength={160} value={brief.headline} onChange={change("headline")} /></label>
        <label>Описание услуги<textarea required maxLength={500} value={brief.description} onChange={change("description")} /></label>
        <label>Стиль и бренд<textarea required maxLength={4000} value={brief.brand_context} onChange={change("brand_context")} /></label>
        <label>Цель кампании<input required maxLength={280} value={brief.campaign_goal} onChange={change("campaign_goal")} /></label>
        <label>Формат креатива<select value={brief.kind} onChange={change("kind")}><option value="image">Изображение</option><option value="video">Видео</option></select></label>
        <button type="submit" value="local" className="primary" disabled={!apiKey || busy}>{busy ? "Готовим варианты…" : "Подготовить рекламные варианты"}</button>
      </form>
      {error ? <p role="alert">{error}</p> : null}
      {drafts.length ? <div role="status">
        <h3>Варианты для согласования</h3>
        {sceneStatus === "unavailable" ? <p>ИИ-план недоступен. Показаны обычные варианты; запрос к модели не выполнялся.</p> : sceneStatus === "requested" ? <p>Запрошен ИИ-план сцены; при недоступности модели использован обычный вариант.</p> : <p>Подготовлены без обращения к ИИ.</p>}
        {drafts.map((item) => <article key={item.creative_id} className="panel">
          <strong>{item.angle} · {item.kind === "video" ? "Видео" : "Изображение"}</strong>
          <p>{item.prompt}</p>
          <small>Код варианта: {item.creative_id}. Не отправлено генератору, не опубликовано.</small>
        </article>)}
      </div> : null}
      {CREATIVE_LIBRARY_ENABLED ? <div className="creative-library">
        <h3>Библиотека креативов</h3>
        <button type="button" className="ghost" disabled={!apiKey || busy} onClick={loadLibrary}>Показать библиотеку</button>
        {library ? <>
          <p className="muted-text">Изображения для скачивания: {(library.owned_images || []).length}. Другие визуалы: {library.visuals.length}. Тесты креативов: {library.trials.length}. Тесты по данным владельца, не подтверждение рекламной площадки. Владелец сохраняет локальный план после проверки; бюджеты не меняются.</p>
          <ul>{library.visuals.map((item) => <li key={item.creative_key}>{item.title_key} · {item.style || "без стиля"} · {item.format || "формат не указан"}</li>)}</ul>
          <ul>{(library.owned_images || []).map(item => <li key={item.receipt_id}>{item.title} <button type="button" disabled={downloading} onClick={() => download(item)}>Скачать файл</button></li>)}</ul>
          <ul>{library.trials.map((trial) => <li key={trial.trial_id}>Тест {trial.trial_id.slice(0, 8)}: {TRIAL_STATUS[trial.status] || trial.status}
            {trial.winner_variant_id ? ` · гипотеза: ${trial.winner_variant_id}` : ""}{trial.applied_winner ? ` · локальный план: ${trial.applied_winner}` : ""}
            {trial.promotion_observation?.basis === "scoped_post_publication_promotion_contacts" &&
             trial.promotion_observation?.causality_proven === false &&
             trial.promotion_observation?.paid_conversions_verified === false &&
             trial.promotion_observation?.recommendation_authorized === false ? <>
              <p>Наблюдения по связанным промоссылкам (не показы или подтверждённые продажи; возможна органика).</p>
              <ul>{Array.isArray(trial.promotion_observation.variants) ? trial.promotion_observation.variants.map((v, i) => <li key={i}>
                {v.variant_id}: {v.status === "observed" && Number.isSafeInteger(v.contacts) && v.contacts >= 0 &&
                  Number.isSafeInteger(v.bookings) && v.bookings >= 0 && v.bookings <= v.contacts ?
                  `контакты: ${v.contacts} · записи: ${v.bookings}` : "надёжная связь с публикацией не установлена"}
              </li>) : null}</ul>
              {Number.isSafeInteger(trial.promotion_observation.ambiguous_contacts) && trial.promotion_observation.ambiguous_contacts > 0 ?
                <p>Не распределены из-за нескольких источников: {trial.promotion_observation.ambiguous_contacts}.</p> : null}
              {trial.promotion_observation.status === "unavailable" ? <p>Подтверждённая связь с промоссылкой пока отсутствует.</p> : null}
            </> : null}</li>)}</ul>
        </> : null}
      </div> : null}
    </section>
  );
}
