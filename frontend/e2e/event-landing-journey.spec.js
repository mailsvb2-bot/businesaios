import { expect, test } from "@playwright/test";

function browserId(name) {
  return String(name || "browser").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

test("event landing owner journey: draft stays private, publish becomes public, unpublish revokes access", async ({ page }, testInfo) => {
  const suffix = browserId(testInfo.project.name);
  const eventId = "event-landing-e2e-" + suffix + "-" + Date.now();
  const title = "Подтверждённое мероприятие " + suffix;

  // Hold a real provider response while the owner starts editing. On a slow
  // workspace restore its lists can grow by thousands of pixels during a click.
  let releaseProvider;
  const providerGate = new Promise((resolve) => { releaseProvider = resolve; });
  let providerFetched = false;
  const providerPattern = "**/api/business-workspace/providers";
  const holdProvider = async (route) => {
    const result = await route.fetch();
    providerFetched = result.status() === 200;
    await providerGate;
    await route.fulfill({ response: result });
  };
  await page.route(providerPattern, holdProvider);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /Подключите бизнес/ })).toBeVisible();

  await page.getByLabel("Название бизнеса").fill("Event landing E2E " + suffix);
  await page.getByLabel("Email владельца").fill("event-landing-" + suffix + "@example.test");
  await page.getByLabel("Сфера").fill("services");
  await page.getByLabel("Город").fill("Amsterdam");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.locator("button.integration-card:not([disabled])").first().click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();

  const registration = page.waitForResponse((response) =>
    response.url().includes("/api/public-site/cta/start") && response.request().method() === "POST");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const response = await registration;
  expect(response.status()).toBe(200);
  const account = await response.json();
  expect(account.owner_session?.api_key).toBeTruthy();

  const launch = page.locator(".event-landing-launch");
  const panel = page.getByRole("dialog", { name: "Редактор страницы мероприятия" });
  await expect(launch.getByRole("heading", { name: "Страница мероприятия" })).toBeVisible();
  await launch.getByRole("button", { name: "Открыть редактор" }).click();
  await expect(panel.getByRole("heading", { name: "Редактор страницы мероприятия" })).toBeVisible();
  await expect.poll(() => providerFetched).toBe(true);
  // Async analysis may expand by hundreds of pixels; it must not sit above write forms.
  const analysisBelowWriteForms = await page.locator(".intelligence-panel").evaluate((analysis) =>
    [".event-landing-editor", '[aria-labelledby="business-settings-title"]'].every((selector) => {
      const form = document.querySelector(selector);
      return form && Boolean(form.compareDocumentPosition(analysis) & Node.DOCUMENT_POSITION_FOLLOWING);
    }));
  expect(analysisBelowWriteForms).toBe(true);

  // The editor must not create document-wide horizontal scrolling on
  // Mobile Chrome / Mobile Safari (same contract as owner onboarding).
  const measureHorizontalOverflow = async () => page.evaluate(() => ({
    viewport: document.documentElement.clientWidth,
    document: document.documentElement.scrollWidth,
    offenders: Array.from(document.querySelectorAll("body *")).filter((node) => {
      const box = node.getBoundingClientRect();
      return box.width > 0 && box.right > document.documentElement.clientWidth + 1;
    }).slice(0, 8).map((node) => ({ element: node.tagName, className: typeof node.className === "string" ? node.className : "" }))
  }));
  const layoutBefore = await measureHorizontalOverflow();
  expect(layoutBefore.document, JSON.stringify(layoutBefore)).toBeLessThanOrEqual(layoutBefore.viewport + 1);
  expect(await panel.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  await panel.getByLabel("ID мероприятия").fill(eventId);
  await panel.getByLabel("Название мероприятия *").fill(title);
  await panel.getByLabel("Описание").fill("Описание создаётся в черновике владельца.");
  // A real committed write with a lost network acknowledgement must not
  // silently discard newer owner edits or create a second server revision.
  const writes = [];
  let releaseFirstResponse;
  const firstResponseGate = new Promise((resolve) => { releaseFirstResponse = resolve; });
  let firstServerStatus;
  const endpointPattern = `**/api/business-workspace/event-landings/${eventId}`;
  const holdFirstCreate = async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    const request = route.request().postDataJSON();
    writes.push(request);
    if (writes.length !== 1) return route.continue();
    try {
      const serverResponse = await route.fetch();
      firstServerStatus = serverResponse.status();
      await firstResponseGate;
      await route.abort("failed");
    } catch (error) {
      await route.abort("failed").catch(() => {});
      throw error;
    }
  };
  await page.route(endpointPattern, holdFirstCreate);
  try {
    const create = panel.getByRole("button", { name: "Создать черновик" });
    await create.scrollIntoViewIfNeeded();
    const before = await create.boundingBox();
    expect(before).not.toBeNull();
    const point = { x: before.x + before.width / 2, y: before.y + before.height / 2 };
    await page.mouse.move(point.x, point.y);
    await page.mouse.down();
    releaseProvider();
    // Prove actual provider restore completed while activation is in flight.
    await expect(page.getByText("Восстанавливаем кабинет и проверяем подключения…")).not.toBeVisible();
    const after = await create.boundingBox();
    expect(after).not.toBeNull();
    expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(1);
    await page.mouse.up();
    await expect.poll(() => firstServerStatus).toBe(200);
    // The form must remain locked while the server response is pending.
    await expect(panel.getByLabel("Название мероприятия *")).toBeDisabled();
    await expect(panel.getByLabel("Описание")).toBeDisabled();
    await expect(panel.getByRole("button", { name: "Создаём…" })).toBeDisabled();
    await expect(panel.getByRole("button", { name: "Закрыть редактор" })).toBeDisabled();
    await page.keyboard.press("Escape");
    await expect(panel).toBeVisible();
  } finally { releaseProvider(); releaseFirstResponse(); }
  await page.unroute(providerPattern, holdProvider);
  await expect(panel.getByRole("alert")).toContainText("Сервер не подтвердил действие");
  await expect(panel.getByLabel("Название мероприятия *")).toHaveValue(title);
  // Closing a locally failed/ambiguous write must not erase the draft or its
  // idempotency key before the owner can reopen and reconcile it.
  await panel.getByRole("button", { name: "Закрыть редактор" }).click();
  await expect(panel).not.toBeVisible();
  await expect(launch.getByRole("button", { name: "Открыть редактор" })).toBeFocused();
  await expect(launch.getByText("В редакторе осталось незавершённое действие.")).toBeVisible();
  await launch.getByRole("button", { name: "Открыть редактор" }).click();
  await expect(panel.getByLabel("Название мероприятия *")).toHaveValue(title);
  await panel.getByRole("button", { name: "Создать черновик" }).click();
  await expect(panel.getByText(/Черновик создан/)).toBeVisible();
  expect(writes).toHaveLength(2);
  expect(writes[1]).toEqual(writes[0]);
  await page.unroute(endpointPattern, holdFirstCreate);
  const layoutAfter = await measureHorizontalOverflow();
  expect(layoutAfter.document, JSON.stringify(layoutAfter)).toBeLessThanOrEqual(layoutAfter.viewport + 1);
  expect(await panel.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  await expect(panel.getByText(/Статус: черновик/)).toBeVisible();
  await panel.getByRole("button", { name: "Мои мероприятия" }).click();
  const existing = panel.getByRole("button", { name: title + " · черновик" });
  await expect(existing).toBeVisible();
  await panel.getByLabel("ID мероприятия").fill("non-existent-event");
  await existing.click();
  await expect(panel.getByLabel("ID мероприятия")).toHaveValue(eventId);
  await expect(panel.getByLabel("Название мероприятия *")).toHaveValue(title);


  const apiPublicUrl = "/api/public-site/events/" +
    encodeURIComponent(account.tenant_id) + "/" +
    encodeURIComponent(account.business_id) + "/" + encodeURIComponent(eventId);
  const unpublished = await page.request.get(apiPublicUrl);
  expect(unpublished.status()).toBe(404);

  await panel.getByRole("button", { name: "Опубликовать" }).click();
  await expect(panel.getByText(/Опубликовано/)).toBeVisible();
  const publicUrl = await panel.locator("a[href*='event_tenant=']").getAttribute("href");
  expect(publicUrl).toContain("event_id=" + encodeURIComponent(eventId));
  const publicPage = await page.context().newPage();
  try {
    await publicPage.goto(publicUrl);
    await expect(publicPage.getByRole("heading", { name: title, level: 1 })).toBeVisible();
    await expect(publicPage.getByText("Описание создаётся в черновике владельца.")).toBeVisible();
    await expect(publicPage.getByRole("heading", { name: "Страница мероприятия" })).toHaveCount(0);
    await publicPage.getByLabel("Email для заявки").fill("guest-" + eventId + "@example.test");
    await publicPage.getByLabel(/Согласен на регистрацию/).check();
    await publicPage.getByRole("button", { name: "Оставить заявку" }).click();
    await expect(publicPage.getByText("Заявка на участие получена.")).toBeVisible();
    await expect(publicPage.getByRole("button", { name: "Скопировать личную ссылку" })).toBeVisible();
    const personalUrl = publicPage.url();
    expect(new URL(personalUrl).search).toEqual(new URL(publicUrl).search);
    expect(new URL(personalUrl).hash.startsWith("#participant=")).toBe(true);
    const show = panel.getByRole("button", { name: "Показать заявки участников" });
    await show.click();
    await expect(panel.getByText("Активных заявок 1")).toBeVisible();
    await publicPage.reload();
    await publicPage.getByRole("button", { name: "Отменить участие" }).click();
    await publicPage.getByRole("button", { name: "Остаться" }).click();
    await publicPage.getByRole("button", { name: "Отменить участие" }).click();
    await publicPage.getByRole("button", { name: "Да, отменить регистрацию" }).click();
    await expect(publicPage.getByRole("heading", { name: "Регистрация отменена" })).toBeVisible();
    await show.click();
    await expect(panel.getByText("Активных заявок 0")).toBeVisible();
    await expect(panel.getByText("Отменили 1")).toBeVisible();
    await publicPage.goto(personalUrl);
    await publicPage.reload();
    await expect(publicPage.getByRole("alert")).toContainText("Регистрация недоступна");
    expect(await publicPage.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  } finally {
    await publicPage.close();
  }

  await panel.getByRole("button", { name: "Снять с публикации" }).click();
  await expect(panel.getByText(/Снято с публикации/)).toBeVisible();
  const removed = await page.request.get(apiPublicUrl);
  expect(removed.status()).toBe(404);
  await page.keyboard.press("Escape");
  await expect(panel).not.toBeVisible();
  await expect(launch.getByRole("button", { name: "Открыть редактор" })).toBeFocused();
});
