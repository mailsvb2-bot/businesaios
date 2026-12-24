import { expect, test } from "@playwright/test";

// Browser fixture: real registered owner/session, substituted ad readouts only.
test("owner sees partial cabinet spend, rereads without spending and recovers", async ({ page }, info) => {
  const slug = info.project.name.replace(/[^a-z0-9]/gi, "-").toLowerCase();
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill("Confirmed spend " + slug);
  await page.getByLabel("Email владельца").fill("spend-" + slug + "@example.test");
  await page.getByLabel("Сфера").fill("services");
  await page.getByLabel("Город").fill("Test");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();
  const response = page.waitForResponse(r => r.url().includes("/api/public-site/cta/start") && r.request().method() === "POST");
  const ownerReady = response.then(async r => { expect(r.status()).toBe(200); return r.json(); });
  let providerRequests = 0, reads = 0, recovered = false, foreign = false;
  await page.route("**/api/business-workspace/commercial/ad-spend/confirmed", async route => {
    const owner = await ownerReady;
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    reads++;
    return route.fulfill({ json: {tenant_id: owner.tenant_id, business_id: foreign ? "alien" : owner.business_id,
      status: recovered ? "confirmed" : "incomplete", totals_minor: {RUB: recovered ? 22000 : 19000},
      campaigns: 2, date_from: "2026-10-23", date_to: "2026-10-23",
      sync_action: {action_type: "event_series@v1", op: "spend_sync",
        tenant_id: owner.tenant_id, business_id: owner.business_id, actor_id: "owner-fixture"} } });
  });
  await page.route("**/api/actions/execute", async route => {
    const owner = await ownerReady, body = route.request().postDataJSON();
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    expect(body.action_type).toBe("event_series@v1");
    expect(body.payload.business_id).toBe(owner.business_id);
    expect(body.payload.op).toBe("spend_sync");
    providerRequests++;
    return route.fulfill({ json: {status: "accepted"} });
  });
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  await ownerReady;
  const card = page.locator(".owner-start-panel article").filter({hasText: "Реклама (из кабинета)"});
  await expect(card).toBeVisible();
  await expect(card.getByText("Неполные данные:", {exact: false})).toBeVisible();
  await expect(card.locator("strong")).toContainText("190");
  await card.getByRole("button", {name: "Обновить из кабинета"}).click();
  await expect(card.getByText(/Запрос принят/)).toBeVisible();
  await expect(card.getByText(/Неполные данные/)).toBeVisible();
  expect(providerRequests).toBe(1);
  recovered = true;
  await card.getByRole("button", {name: "Перечитать подтверждённые расходы"}).click();
  await expect(card.getByText(/кампаний: 2/)).toBeVisible();
  await expect(card.locator("strong")).toContainText("220");
  expect(providerRequests).toBe(1); // read-only recheck, no provider effect
  foreign = true;
  await card.getByRole("button", {name: "Перечитать подтверждённые расходы"}).click();
  await expect(card).toHaveCount(0);
  expect(reads).toBeGreaterThanOrEqual(3);
});
