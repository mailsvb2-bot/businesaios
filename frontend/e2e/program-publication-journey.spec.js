import { expect, test } from "@playwright/test";

function browserId(value) {
  return String(value || "browser").toLowerCase().replace(/[^a-z0-9]+/g, "-");
}

test("owner creates and publishes a multi-lesson program through the canonical catalog", async ({ page }, testInfo) => {
  const suffix = browserId(testInfo.project.name);
  const title = "Обучающая программа " + suffix;
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /Подключите бизнес/ })).toBeVisible();
  await page.getByLabel("Название бизнеса").fill("Programs E2E " + suffix);
  await page.getByLabel("Email владельца").fill("programs-" + suffix + "@example.test");
  await page.getByLabel("Сфера").fill("education");
  await page.getByLabel("Город").fill("Amsterdam");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.locator("button.integration-card:not([disabled])").first().click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();

  const registration = page.waitForResponse((response) =>
    response.url().includes("/api/public-site/cta/start") &&
    response.request().method() === "POST");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const result = await registration;
  expect(result.status()).toBe(200);
  const account = await result.json();
  expect(account.owner_session?.api_key).toBeTruthy();

  const salesNav = page.getByRole("link", {name: "Продажи", exact: true});
  const openPanel = page.getByText("Открыть программы обучения", {exact: true});
  await expect(salesNav.or(openPanel)).toBeVisible();
  if (await salesNav.isVisible()) await salesNav.click();
  else await openPanel.click();
  const panel = page.getByRole("region", { name: "Программы обучения" });
  await expect(panel.getByRole("heading", { name: "Программы обучения" })).toBeVisible();
  await panel.getByLabel("Название программы").fill(title);
  await panel.getByLabel("Название урока").fill("Вводный урок");
  await panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала")
    .fill("https://example.org/lesson-one");
  // Complete the focused edit before the real pointer action: mobile WebKit
  // may reposition the viewport while dismissing the input focus.
  await panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала").press("Tab");
  const addLesson = panel.getByRole("button", { name: "Добавить урок", exact: true });
  await expect(addLesson).toBeEnabled();
  await addLesson.scrollIntoViewIfNeeded();
  await addLesson.click();
  await expect(panel.getByLabel("Название урока")).toHaveCount(2);
  await panel.getByLabel("Название урока").nth(1).fill("Практическое занятие");
  await panel.getByLabel("Тип материала").nth(1).selectOption("task");
  await panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала")
    .nth(1).fill("asset:practice-lesson");
  const apiPath = "/api/business-workspace/programs";
  const before = await page.request.get(apiPath, {
    headers: { "X-API-Key": account.owner_session.api_key },
  });
  expect(before.status()).toBe(200);
  expect((await before.json()).programs).toEqual([]);

  // Finish editing before scrolling to the action. Mobile WebKit can move the
  // viewport when the focused input loses focus during a pointer interaction.
  await panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала")
    .nth(1).press("Tab");
  const publishButton = panel.getByRole("button", { name: "Опубликовать программу", exact: true });
  await expect(publishButton).toBeEnabled();
  await publishButton.scrollIntoViewIfNeeded();
  const [publication] = await Promise.all([
    page.waitForResponse((response) =>
      new URL(response.url()).pathname === apiPath &&
      response.request().method() === "POST"),
    publishButton.click(),
  ]);
  expect(publication.status()).toBe(200);
  const publishedReceipt = await publication.json();
  expect(publishedReceipt.title).toBe(title);
  expect(publishedReceipt.status).toBe("active");
  await expect(panel.getByRole("status", { name: "Результат работы с программой" })).toContainText("Программа сохранена и опубликована");
  await expect(panel.getByText(title)).toBeVisible();
  await expect(panel.getByText("Уроков: 2")).toBeVisible();
  await panel.getByRole("button", { name: "Обновить каталог" }).click();
  await expect(panel.getByText(title)).toBeVisible();
  const receipt = await page.request.get(apiPath, {
    headers: { "X-API-Key": account.owner_session.api_key },
  });
  expect(receipt.status()).toBe(200);
  const programs = (await receipt.json()).programs;
  expect(programs).toHaveLength(1);
  expect(programs[0].title).toBe(title);
  expect(programs[0].status).toBe("active");
  expect(programs[0].lessons.map((item) => item.position)).toEqual([1, 2]);
  expect(programs[0].lessons.map((item) => item.content_kind)).toEqual(["link", "task"]);
  expect(programs[0].tenant_id).toBe(account.tenant_id);
  expect(programs[0].business_id).toBe(account.business_id);
  // The owner can safely leave a draft and resume it without retyping lessons.
  const draftTitle = "Черновик программы " + suffix;
  await panel.getByLabel("Название программы").fill(draftTitle);
  await panel.getByRole("button", { name: "Сохранить черновик" }).click();
  await expect(panel.getByText(/Черновик сохранён в ClientPlatform/)).toBeVisible();
  await panel.getByRole("button", { name: "Новая программа" }).click();
  await expect(panel.getByText(draftTitle)).toBeVisible();
  await panel.getByRole("button", { name: "Обновить каталог" }).click();
  await panel.getByRole("button", { name: "Продолжить черновик" }).click();
  await expect(panel.getByLabel("Название программы")).toHaveValue(draftTitle);
  await panel.getByLabel("Название урока").fill("Первый сохранённый урок");
  await panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала")
    .fill("https://example.org/saved-lesson");
  // The actual owner now reconciles a damaged command response with one
  // exact signed GET for the expected next revision. Test both a valid
  // readback (no repeated mutation) and a damaged readback (same-key retry).
  const saveKeys = [],readbacks = [];
  let phase = "confirmed", targetDraft = null, expectedRevision = null;
  await page.route("**/api/business-workspace/program-drafts/*", async route => {
    const data = route.request().postDataJSON();
    if (data?.action !== "save") return route.continue();
    saveKeys.push(data.idempotency_key);
    const actualDraft=new URL(route.request().url()).pathname.split("/").at(-1);
    targetDraft ??= actualDraft;expect(actualDraft).toBe(targetDraft);
    expect(route.request().headers()["x-api-key"]).toBe(account.owner_session.api_key);
    if (phase === "retry") return route.continue();
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    const saved = await response.json();
    expect(saved.id).toBe(targetDraft);
    expectedRevision=data.expected_revision+1;expect(saved.revision).toBe(expectedRevision);
    saved.lessons[0].content_ref = "https://example.org/wrong-material";
    await route.fulfill({ response, json: saved });
  });
  await page.route("**/api/business-workspace/programs/*",async route=>{
    if(route.request().method()!=="GET"||new URL(route.request().url()).pathname.split("/").at(-1)!==targetDraft)return route.continue();
    expect(route.request().headers()["x-api-key"]).toBe(account.owner_session.api_key);
    const response=await route.fetch();expect(response.status()).toBe(200);
    const current=await response.json();
    expect(current.id).toBe(targetDraft);expect(current.revision).toBe(expectedRevision);
    expect(current.lessons[0].content_ref).toBe(phase==="confirmed"?"https://example.org/saved-lesson":"https://example.org/saved-lesson-v2");
    readbacks.push({phase,id:current.id,revision:current.revision});
    if(phase==="unconfirmed")current.lessons[0].content_ref="https://example.org/wrong-readback";
    await route.fulfill({response,json:current});
  });
  const saveButton=panel.getByRole("button", { name: "Сохранить черновик" });
  await saveButton.click();
  await expect(panel.getByText(/Черновик сохранён в ClientPlatform/)).toBeVisible();
  expect(saveKeys).toHaveLength(1);
  expect(readbacks).toEqual([{phase:"confirmed",id:targetDraft,revision:expectedRevision}]);
  // When neither POST nor exact GET confirms the content, the UI must not
  // claim success. Only the exact same-key retry may confirm the saved draft.
  phase="unconfirmed";
  await panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала").fill("https://example.org/saved-lesson-v2");
  await saveButton.click();
  await expect(panel.getByText(/Черновик не подтверждён: Сервер не подтвердил точную версию черновика/)).toBeVisible();
  await expect(panel.getByText(/Черновик сохранён в ClientPlatform/)).toHaveCount(0);
  await expect(panel.getByRole("region",{name:"Неподтверждённая операция программы"})).toBeVisible();
  await expect(panel.getByRole("button",{name:"Новая программа"})).toBeDisabled();
  await expect(panel.getByRole("button",{name:"Опубликовать черновик"})).toBeDisabled();
  await expect(panel.getByLabel("Название программы")).toBeDisabled();
  await expect(panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала")).toBeDisabled();
  await expect(saveButton).toBeEnabled();
  expect(saveKeys).toHaveLength(2);expect(saveKeys[1]).not.toBe(saveKeys[0]);
  expect(readbacks).toHaveLength(2);expect(readbacks[1]).toEqual({phase:"unconfirmed",id:targetDraft,revision:readbacks[0].revision+1});
  phase="retry";
  await saveButton.click();
  await expect(panel.getByText(/Черновик сохранён в ClientPlatform/)).toBeVisible();
  expect(saveKeys).toEqual([saveKeys[0],saveKeys[1],saveKeys[1]]);
  expect(readbacks).toHaveLength(2);
  await page.unroute("**/api/business-workspace/program-drafts/*");
  await page.unroute("**/api/business-workspace/programs/*");
  await panel.getByRole("button", { name: "Опубликовать черновик" }).click();
  await expect(panel.getByText(/Программа сохранена и опубликована/)).toBeVisible();
  const finalReceipt = await page.request.get(apiPath, {
    headers: { "X-API-Key": account.owner_session.api_key },
  });
  expect(finalReceipt.status()).toBe(200);
  const finalPrograms = (await finalReceipt.json()).programs;
  expect(finalPrograms).toHaveLength(2);
  const newProgram = finalPrograms.find((item) => item.title === draftTitle);
  expect(newProgram?.status).toBe("active");
  expect(newProgram?.lessons.map((item) => item.title)).toEqual(["Первый сохранённый урок"]);
  expect(newProgram?.lessons.map((item) => item.content_ref)).toEqual(["https://example.org/saved-lesson-v2"]);
  const draftReceipt = await page.request.get("/api/business-workspace/program-drafts", {
    headers: { "X-API-Key": account.owner_session.api_key },
  });
  expect(draftReceipt.status()).toBe(200);
  expect((await draftReceipt.json()).drafts).toEqual([]);

  // The enrollment UI must use the canonical customer list, never require a
  // manually copied UUID or synthesize a customer when the business has none.
  await expect(panel.getByLabel("Выберите существующего клиента")).toHaveCount(2);
  await expect(panel.getByText("Активных клиентов пока нет", { exact: false })).toHaveCount(2);
  await expect(panel.getByRole("button", { name: "Зачислить без отправки материалов" })).toHaveCount(2);
  for (const enrollButton of await panel.getByRole("button", { name: "Зачислить без отправки материалов" }).all()) {
    await expect(enrollButton).toBeDisabled();
  }
  const enrollmentMissingCustomer = await page.request.post(
    apiPath + "/" + encodeURIComponent(newProgram.id) + "/enrollments",
    { headers: { "X-API-Key": account.owner_session.api_key },
      data: { customer_id: "00000000-0000-4000-8000-000000000001" } },
  );
  expect(enrollmentMissingCustomer.status()).toBe(404);


  // Archiving the currently opened draft must close its editor after the
  // durable server receipt, rather than leave an archived draft editable.
  const archivedTitle = "Архивируемый черновик " + suffix;
  await panel.getByLabel("Название программы").fill(archivedTitle);
  await panel.getByRole("button", { name: "Сохранить черновик" }).click();
  await expect(panel.getByRole("button", { name: "Опубликовать черновик" })).toBeVisible();
  await panel.getByRole("button", { name: "Архивировать черновик" }).click();
  await expect(panel.getByText("Черновик архивирован. Опубликованные программы не затронуты.")).toBeVisible();
  await expect(panel.getByLabel("Название программы")).toHaveValue("");
  await expect(panel.getByRole("button", { name: "Опубликовать программу" })).toBeVisible();
  await expect(panel.getByRole("button", { name: "Продолжить черновик" })).toHaveCount(0);
  const archivedDrafts = await page.request.get("/api/business-workspace/program-drafts", {
    headers: { "X-API-Key": account.owner_session.api_key },
  });
  expect(archivedDrafts.status()).toBe(200);
  expect((await archivedDrafts.json()).drafts).toEqual([]);

  const overflow = await page.evaluate(() =>
    document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
  expect(overflow).toBe(false);
  const stored = await page.evaluate(() =>
    [...Object.entries(localStorage), ...Object.entries(sessionStorage)]
      .some(([key, value]) => (key + value).includes("ak_")));
  expect(stored).toBe(false);
});
