import { expect, test } from "@playwright/test";

test("support console rejects owner credentials and processes bounded cases without key persistence", async ({ page }) => {
  const item = {
    id: "0c2d6f9e-558a-42ba-aa3e-99135c3be0aa",
    tenant_id: "tenant-a", business_id: "business-a", category: "technical",
    summary: "Messages are not delivered", created_by_member_id: "owner-a",
    status: "open", claimed_by_operator_user_id: null, revision: 1,
    created_at: "2026-10-09T12:00:00+00:00",
    updated_at: "2026-10-09T12:00:00+00:00",
    claimed_at: null, resolved_at: null
  };
  const observed = [];
  let diagnosticGrant = false;
  let diagnosticViews = 0;
  let resolvedReceipt = null;
  let expiry = Date.now() + 60_000;
  await page.route("**/api/platform-support/**", async (route) => {
    const req = route.request();
    const key = req.headers()["x-api-key"];
    const path = new URL(req.url()).pathname;
    const respond = (status, body) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (key !== "scoped-operator-key") {
      return respond(key === "owner-key" ? 403 : 401, { detail: "support_case_operator_scope_required" });
    }
    if (path.endsWith("/session")) {
      return respond(200, {
        tenant_id: "tenant-a", business_id: "business-a", operator_id: "operator-one",
        can_manage_cases: true
      });
    }
    const importedId = "00000000-0000-0000-0000-000000000098";
    if (req.method() === "GET" && path.endsWith("/cases/" + importedId + "/history")) {
      return respond(200, {
        case_id: importedId, revision: 3, total: 3, truncated: false,
        entries: [
          { revision: 1, action: "created", status: "open", occurred_at: item.created_at, source: "clientplatform" },
          { revision: 2, action: "claimed", status: "claimed", occurred_at: item.created_at, source: "clientplatform" },
          { revision: 3, action: "migration_requeued", status: "open", occurred_at: item.updated_at, source: "migration" },
        ]
      });
    }
    if (req.method() === "GET" && path.endsWith("/cases/" + importedId))
      return respond(200, { ...item, id: importedId, summary: "Imported support case", status: "open", revision: 3,
        claimed_by_operator_user_id: null, resolved_at: null });
    if (path.endsWith("/cases")) return respond(200, { cases: item.status === "resolved" ? [] : [item] });
    if (req.method() === "GET" && path.endsWith("/cases/" + item.id + "/history")) {
      const entries = [{ revision: 1, action: "created", status: "open", occurred_at: item.created_at }];
      if (item.revision >= 2) {
        entries.push({ revision: 2, action: "claimed", status: "claimed", occurred_at: item.updated_at });
      }
      if (item.revision >= 3) {
        entries.push({ revision: 3, action: "resolved", status: "resolved", occurred_at: item.updated_at });
      }
      return respond(200, {
        case_id: item.id, revision: item.revision, total: entries.length,
        truncated: false, entries
      });
    }
    if (req.method() === "GET" && path.endsWith("/cases/" + item.id + "/access")) {
      return respond(200, {
        case_id: item.id, active: diagnosticGrant && item.status === "claimed",
        grant_id: diagnosticGrant ? "consent-fixture" : null,
        expires_at_ms: diagnosticGrant ? expiry : null,
        reason: diagnosticGrant ? "active" : "not_granted",
      });
    }
    if (req.method() === "POST" && path.endsWith("/cases/" + item.id + "/diagnostics")) {
      if (!diagnosticGrant || item.status !== "claimed")
        return respond(409, { detail: "support_access_no_live_consent" });
      expect(Object.keys(req.postDataJSON())).toEqual(["idempotency_key"]);
      diagnosticViews++;
      return respond(200, {
        case_id: item.id, grant_id: "consent-fixture", observed_at_ms: 1000,
        window_hours: 24, counts: { messages: 3, payments: 0, programs: 1, support: 2 },
      });
    }
    if (req.method() === "POST" && path.endsWith("/cases/" + item.id + "/revoke-access")) {
      expect(req.postDataJSON().grant_id).toBe("consent-fixture");
      expect(req.postDataJSON().idempotency_key).toMatch(/^support-diagnostic-/);
      diagnosticGrant = false;
      return respond(200, {
        case_id: item.id, grant_id: "consent-fixture", active: false, reason: "revoked",
      });
    }
    if (req.method() === "GET" && path.endsWith("/cases/" + item.id)) {
      return respond(200, item);
    }
    if (req.method() === "POST" && path.includes("/cases/")) {
      const action = path.split("/").pop();
      const body = req.postDataJSON();
      observed.push({ action, ...body });
      if(action === "resolve" && resolvedReceipt && body.expected_revision === resolvedReceipt.expected_revision && body.idempotency_key === resolvedReceipt.idempotency_key) return respond(200,item);
      if (body.expected_revision !== item.revision) {
        return respond(409, { detail: "support_case_revision_conflict" });
      }
      if (action === "claim" && item.status === "open") {
        item.status = "claimed";
        item.claimed_by_operator_user_id = "operator-one";
      } else if (action === "resolve" && item.status === "claimed") {
        item.status = "resolved";
      } else {
        return respond(409, { detail: "support_case_not_claimed_by_operator" });
      }
      item.revision += 1;
      if(action==="resolve"){resolvedReceipt={...body};return route.abort();}
      return respond(200, item);
    }
    return respond(404, { detail: "not_found" });
  });

  await page.goto("/?support_console=1");
  await expect(page.getByRole("heading", { name: "Очередь обращений" })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Подключите бизнес/ })).toHaveCount(0);
  const secret = page.getByLabel("Ключ доступа оператора");
  await secret.fill("owner-key");
  await page.getByRole("button", { name: "Войти в поддержку" }).click();
  await expect(page.getByRole("alert")).toContainText("Не удалось открыть очередь");
  await expect(page.getByText("Messages are not delivered")).toHaveCount(0);

  await secret.fill("scoped-operator-key");
  await page.getByRole("button", { name: "Войти в поддержку" }).click();
  await expect(page.getByText("Messages are not delivered")).toBeVisible();
  await expect(page.getByText("Бизнес: business-a")).toBeVisible();
  await page.getByRole("button", { name: "Показать историю" }).click();
  await expect(page.getByText("Подтверждено событий: 1")).toBeVisible();
  await expect(page.getByText(/Создано ·/)).toBeVisible();
  await page.getByRole("button", { name: "Скрыть историю" }).click();
  await page.getByRole("button", { name: "Взять в работу" }).click();
  await expect(page.getByRole("button", { name: "Закрыть обращение" })).toBeVisible();
  await page.getByRole("button", { name: "Проверить согласие владельца" }).click();
  await expect(page.getByText("Согласие: отсутствует.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Просмотреть ограниченную диагностику" })).toHaveCount(0);
  diagnosticGrant = true;
  await page.getByRole("button", { name: "Проверить согласие владельца" }).click();
  await expect(page.getByText("Согласие: действует.")).toBeVisible();
  await page.getByRole("button", { name: "Просмотреть ограниченную диагностику" }).click();
  await expect(page.getByText(/сообщения — 3/)).toBeVisible();
  await expect(page.getByText(/программы — 1/)).toBeVisible();
  expect(diagnosticViews).toBe(1);
  // A refresh erases previously disclosed data rather than retaining stale counts.
  await page.getByRole("button", { name: "Обновить очередь" }).click();
  await expect(page.getByText(/сообщения — 3/)).toHaveCount(0);
  await page.getByRole("button", { name: "Проверить согласие владельца" }).click();
  await page.getByRole("button", { name: "Просмотреть ограниченную диагностику" }).click();
  await expect(page.getByText(/сообщения — 3/)).toBeVisible();
  diagnosticGrant = false;
  await expect(page.getByText(/сообщения — 3/)).toHaveCount(0, { timeout: 8000 });
  diagnosticGrant = true;
  await page.clock.install({ time: new Date() });
  expiry = Date.now() + 60_000;
  await page.getByRole("button", { name: "Проверить согласие владельца" }).click();
  await page.getByRole("button", { name: "Просмотреть ограниченную диагностику" }).click();
  await expect(page.getByText(/сообщения — 3/)).toBeVisible();
  await page.clock.fastForward(61_000);
  await expect(page.getByText(/сообщения — 3/)).toHaveCount(0);
  expiry = Date.now() + 120_000;
  await page.getByRole("button", { name: "Проверить согласие владельца" }).click();
  await page.getByRole("button", { name: "Прекратить диагностический доступ" }).click();
  await expect(page.getByText("Диагностический доступ прекращён. Обращение осталось в работе.")).toBeVisible();
  await expect(page.getByText(/сообщения — 3/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Просмотреть ограниченную диагностику" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Закрыть обращение" })).toBeVisible();
  await page.getByRole("button", { name: "Закрыть обращение" }).click();
  const recovery=page.getByRole("region",{name:"Сверка исходного действия оператора"});
  await expect(recovery).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("Статус операции неизвестен");
  await page.getByRole("button", { name: "Обновить очередь" }).click();
  await expect(page.getByText("В очереди нет открытых обращений.")).toBeVisible();
  await expect(recovery).toBeVisible();
  await recovery.getByRole("button",{name:"Повторить исходное действие"}).click();
  await expect(recovery).toHaveCount(0);
  await expect(page.getByText("В очереди нет открытых обращений.")).toBeVisible();
  await expect(page.getByText("Messages are not delivered")).toHaveCount(0);
  const lookup = page.getByLabel("Номер обращения");
  await lookup.fill("not-a-uuid");
  await page.getByRole("button", { name: "Найти историю" }).click();
  await expect(page.getByRole("alert")).toContainText("Введите корректный номер");
  await lookup.fill("00000000-0000-0000-0000-000000000099");
  await page.getByRole("button", { name: "Найти историю" }).click();
  await expect(page.getByRole("alert")).toContainText("Не удалось получить обращение");
  await lookup.fill(item.id);
  await page.getByRole("button", { name: "Найти историю" }).click();
  await expect(page.getByRole("region", { name: "Результат поиска истории" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Результат поиска истории" })).toContainText(item.summary);
  await expect(page.getByRole("region", { name: "Результат поиска истории" })).toContainText("resolved");
  await expect(page.getByText("Подтверждено событий: 3")).toBeVisible();
  await expect(page.getByText(/Взято в работу ·/)).toBeVisible();
  await expect(page.getByText(/Решено ·/)).toBeVisible();
  await lookup.fill("00000000-0000-0000-0000-000000000098");
  await page.getByRole("button", { name: "Найти историю" }).click();
  await expect(page.getByRole("region", { name: "Результат поиска истории" })).toContainText("Imported support case");
  await expect(page.getByText(/Возвращено в очередь при переносе ·/)).toBeVisible();
  await expect(page.getByText(/Из истории ClientPlatform/)).toHaveCount(2);
  expect(observed.map((row) => row.action)).toEqual(["claim", "resolve", "resolve"]);
  expect(observed.map((row) => row.expected_revision)).toEqual([1, 2, 2]);
  expect(observed[2]).toEqual(observed[1]);
  expect(observed.every((row) => String(row.idempotency_key).startsWith("support-op-"))).toBe(true);
  const containsSecret = await page.evaluate(() => {
    const text = [...[localStorage, sessionStorage]].flatMap((store) =>
      Array.from({ length: store.length }, (_, i) => store.key(i) + "=" + store.getItem(store.key(i)))
    ).join(" ");
    return text.includes("scoped-operator-key");
  });
  expect(containsSecret).toBe(false);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
  expect(overflow).toBe(false);

  await page.reload();
  await expect(page.getByLabel("Ключ доступа оператора")).toHaveValue("");
  await expect(page.getByText("Messages are not delivered")).toHaveCount(0);
});
