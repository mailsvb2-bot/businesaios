import { useRef, useState } from "react";

// The self-attestation screen uses only the participant's own previously issued
// user credential. Neither credential nor review code is persisted or placed in URLs.
export function AccountReviewConsole({ apiBase }) {
  const [key, setKey] = useState("");
  const [code, setCode] = useState("");
  const [review, setReview] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const reset = () => { generation.current++; setBusy(false); setError(""); setReview(null); };
  const submit = async (action) => {
    if (busy || (["confirm", "withdraw"].includes(action) && !review?.review_valid)) return;
    const version = ++generation.current;
    setBusy(true); setError("");
    try {
      const response = await fetch(apiBase.replace(/\/$/, "") + "/business-workspace/team/account-consolidation/review", {
        method: "POST", headers: { "X-API-Key": key.trim(), "Content-Type": "application/json" },
        credentials: "omit", cache: "no-store",
        body: JSON.stringify({ action, review_id: code.trim(), ...(["confirm", "withdraw"].includes(action) ? { preview_fingerprint: review.preview_fingerprint } : {}) })
      });
      if (version !== generation.current) return;
      if (!response.ok) {
        if ([401, 403].includes(response.status)) setKey("");
        throw new Error("Проверка недоступна для этого аккаунта или устарела.");
      }
      const result = await response.json();
      if (version === generation.current) setReview(result);
    } catch (reason) {
      if (version === generation.current) { setReview(null); setError(reason.message); }
    } finally { if (version === generation.current) setBusy(false); }
  };
  return <main className="workspace-card">
    <h1>Личное подтверждение доступа к аккаунту</h1>
    <p>Введите код, полученный от владельца бизнеса, и собственный ранее выданный ключ. Объединение и изменение прав не выполняются.</p>
    <form onSubmit={event => { event.preventDefault(); submit("participant_status"); }}>
      <label>Код проверки<input required autoComplete="off" maxLength={32} pattern="[0-9a-f]{32}" value={code} onChange={event => { reset(); setCode(event.target.value); }} /></label>
      <label>Личный ключ доступа<input required type="password" autoComplete="off" value={key} onChange={event => { reset(); setKey(event.target.value); }} /></label>
      <button disabled={busy}>Проверить запрос</button>
      <button type="button" onClick={() => { reset(); setKey(""); setCode(""); }}>Очистить доступ</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {review && <section role="status">
      <p>Аккаунты: {review.source_user_id} → {review.target_user_id}</p>
      {!review.review_valid ? <p>{review.self_withdrawn ? "Ваше подтверждение отозвано." : "Срок истёк, права изменены или участник отказался."}</p> : <>
        {review.self_confirmed ? <p>Ваше подтверждение сохранено.</p> :
          <button type="button" disabled={busy} onClick={() => submit("confirm")}>Подтверждаю доступ к своему аккаунту</button>}
        <button type="button" disabled={busy} onClick={() => submit("withdraw")}>Отказаться или отозвать подтверждение</button>
      </>}
      <p>Это не разрешение на объединение аккаунтов.</p>
    </section>}
  </main>;
}
