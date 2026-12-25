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
  // The actual dashboard includes a long Russian badge. Prove it and its
  // title remain fully visible, not clipped, when owner checks a narrow phone.
  const ownerPanel = page.locator(".owner-start-panel");
  const ownerBadge = ownerPanel.locator(".panel-title-row .privacy-badge");
  await expect(ownerBadge).toHaveText("Только подтверждённые факты");
  const originalViewport = page.viewportSize();
  for (const width of [320, 390, 430, 768]) {
    await page.setViewportSize({width, height: originalViewport.height});
    const layout = await ownerPanel.locator(".panel-title-row").evaluate(row => {
      const rowBox = row.getBoundingClientRect();
      const bounds = node => {
        const range = document.createRange();
        range.selectNodeContents(node);
        return [...range.getClientRects()].filter(rect => rect.width && rect.height);
      };
      const visible = node => {
        const box = node.getBoundingClientRect();
        return box.left >= rowBox.left - 1 && box.right <= rowBox.right + 1 &&
          bounds(node).every(rect => rect.left >= box.left - 1 && rect.right <= box.right + 1);
      };
      const badge = row.querySelector(".privacy-badge");
      return {viewport: document.documentElement.clientWidth, document: document.documentElement.scrollWidth,
        titleVisible: visible(row.querySelector("h2")), badgeVisible: visible(badge)};
    });
    expect(layout.titleVisible && layout.badgeVisible, JSON.stringify(layout)).toBe(true);
    expect(layout.document, JSON.stringify(layout)).toBeLessThanOrEqual(layout.viewport + 1);
    await expect(ownerBadge).toHaveText("Только подтверждённые факты");
  }
  await page.setViewportSize(originalViewport);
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
