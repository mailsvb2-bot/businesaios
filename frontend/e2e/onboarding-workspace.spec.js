import { expect, test } from "@playwright/test";
import fs from "node:fs";

const proofContract = JSON.parse(fs.readFileSync(new URL("./project-matrix.json", import.meta.url), "utf8"));
const canonicalScenario = proofContract.scenarios?.find((item) => item?.id === "onboarding_owner_workspace");
if (!canonicalScenario?.title || canonicalScenario.file !== "onboarding-workspace.spec.js") {
  throw new Error("invalid canonical onboarding browser scenario contract");
}

function projectIdentity(projectName) {
  const slug = String(projectName || "browser").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  return {
    businessName: `Canonical Browser E2E ${projectName}`,
    email: `browser-e2e+${slug}@example.test`
  };
}

async function persistentBrowserStateContains(page, secret) {
  const webStorageContains = await page.evaluate((needle) => {
    const values = [];
    for (const storage of [localStorage, sessionStorage]) {
      for (let index = 0; index < storage.length; index += 1) {
        const key = storage.key(index);
        values.push(key, storage.getItem(key));
      }
    }
    return values.some((value) => String(value || "").includes(needle));
  }, secret);
  const cookieContains = (await page.context().cookies()).some((cookie) => String(cookie.value || "").includes(secret));
  const indexedDbCreated = await page.evaluate(async () => (await indexedDB.databases()).length > 0);
  return webStorageContains || cookieContains || indexedDbCreated;
}

async function hasNoHorizontalOverflow(page) {
  return page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1);
}

async function answerNextDiscoveryQuestion(page, discovery) {
  const next = (Array.isArray(discovery?.fields) ? discovery.fields : []).find((field) => !field?.covered);
  if (!next) return null;
  const panel = page.locator(`[data-discovery-field-key="${next.key}"]`);
  await expect(panel).toBeVisible();

  if (next.value_kind === "money_minor") {
    await panel.getByLabel("Сумма в минимальных единицах").fill("125000");
    await panel.getByLabel("Валюта").fill("RUB");
  } else if (next.value_kind === "percentage") {
    await panel.locator('input[inputmode="decimal"]').fill("32.5");
  } else if (next.value_kind === "client_presence") {
    await panel.locator("select").selectOption("yes");
  } else {
    await panel.locator("input").first().fill(`Browser discovery ${next.key}`);
  }

  const assertionPromise = page.waitForResponse((response) =>
    response.url().includes("/api/business-workspace/discovery/assertions")
      && response.request().method() === "POST");
  await panel.getByRole("button", { name: "Сохранить ответ" }).click();
  const assertionResponse = await assertionPromise;
  expect(assertionResponse.status()).toBe(200);
  return { fieldKey: next.key, payload: await assertionResponse.json() };
}

test(canonicalScenario.title, async ({ page }, testInfo) => {
  const { businessName, email } = projectIdentity(testInfo.project.name);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /Подключите бизнес/ })).toBeVisible();
  expect(await hasNoHorizontalOverflow(page)).toBe(true);

  await page.getByLabel("Название бизнеса").fill(businessName);
  await page.getByLabel("Email владельца").fill(email);
  await page.getByLabel("Сфера").fill("services");
  await page.getByLabel("Город").fill("Amsterdam");
  await page.getByRole("button", { name: /Продолжить/ }).click();

  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();

  const integration = page.locator("button.integration-card:not([disabled])").first();
  await expect(integration).toBeVisible();
  const providerTitle = (await integration.locator("strong").innerText()).trim();
  await integration.click();
  await expect(page.getByText("Выбрано ✓").first()).toBeVisible();
  await page.getByRole("button", { name: /Продолжить/ }).click();

  await page.getByRole("button", { name: /Советник/ }).click();
  const ctaResponsePromise = page.waitForResponse((response) => response.url().includes("/api/public-site/cta/start") && response.request().method() === "POST");
  const workspaceResponsePromise = page.waitForResponse((response) => response.url().includes("/api/business-workspace/providers") && response.request().method() === "GET");
  const discoveryResponsePromise = page.waitForResponse((response) => response.url().includes("/api/business-workspace/discovery") && response.request().method() === "GET");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();

  const ctaResponse = await ctaResponsePromise;
  expect(ctaResponse.status()).toBe(200);
  const cta = await ctaResponse.json();
  const ownerKey = cta?.owner_session?.api_key;
  expect(Boolean(typeof ownerKey === "string" && ownerKey.includes("."))).toBe(true);
  expect(cta.write_actions_enabled).toBe(false);
  expect(cta.approval_required_before_execution).toBe(true);

  const workspaceResponse = await workspaceResponsePromise;
  expect(workspaceResponse.status()).toBe(200);
  const workspace = await workspaceResponse.json();
  expect(workspace.scope_source).toBe("authenticated_owner_session");
  expect(workspace.write_actions_enabled).toBe(false);

  const discoveryResponse = await discoveryResponsePromise;
  expect(discoveryResponse.status()).toBe(200);
  const discovery = await discoveryResponse.json();
  expect(discovery.schema_version).toBe("business_discovery_workspace@v1");
  await expect(page.getByRole("heading", { name: "Знакомство с бизнесом" })).toBeVisible();
  const answeredDiscovery = await answerNextDiscoveryQuestion(page, discovery);
  if (answeredDiscovery) {
    expect(answeredDiscovery.payload?.assertion?.fact_id).toBeTruthy();
    const answeredField = answeredDiscovery.payload?.fields?.find((field) => field.key === answeredDiscovery.fieldKey);
    expect(answeredField?.owner_asserted).toBe(true);
    await page.locator("details.discovery-known-facts").evaluate((node) => { node.open = true; });
    await expect(page.locator(".discovery-status.owner").filter({ hasText: "Со слов владельца" }).first()).toBeVisible();
  }

  await expect(page.getByRole("heading", { name: businessName, level: 1 })).toBeVisible();
  await expect(page.getByText("Только чтение", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: new RegExp(providerTitle) })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Первый полезный результат" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Где бизнес теряет время и деньги" })).toBeVisible();
  await page.getByText("Добавить реальный факт о повторяющемся процессе").click();
  await page.getByLabel("Процесс").fill("browser_followup");
  await page.getByLabel("Когда произошло").fill(new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString().slice(0, 16));
  await page.getByLabel("Ручное время, мин").fill("20");
  const processWritePromise = page.waitForResponse((response) => response.url().includes("/api/business-workspace/process-observations") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Сохранить факт" }).click();
  expect((await processWritePromise).status()).toBe(200);
  await expect(page.getByText(/Факт сохранён как owner-asserted evidence/)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Продажи", level: 2 })).toBeVisible();
  await expect(page.getByText("Нули вместо неизвестных значений не подставляются.")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Подключить HubSpot" })).toBeVisible();
  const roadmapCapability = workspace.capabilities.find((item) => item.id === "acquisition.whatsapp_reactivation");
  expect(roadmapCapability?.connectable).toBe(false);
  await page.locator("details.capability-roadmap").evaluate((node) => { node.open = true; });
  const roadmapCard = page.locator("article.capability-card", { hasText: "WhatsApp-реактивация" });
  await expect(roadmapCard).toBeVisible();
  await expect(roadmapCard.getByRole("button")).toHaveCount(0);
  await expect(page.getByText("Не удалось открыть защищённый workspace интеграций.")).toHaveCount(0);
  expect(await hasNoHorizontalOverflow(page)).toBe(true);
  expect(await persistentBrowserStateContains(page, ownerKey)).toBe(false);

  const cookiesAfterCreate = await page.context().cookies();
  const resumeCookie = cookiesAfterCreate.find((cookie) => cookie.name === "businessaios_owner_resume");
  const accountCookie = cookiesAfterCreate.find((cookie) => cookie.name === "businessaios_owner_account");
  expect(Boolean(resumeCookie?.httpOnly)).toBe(true);
  expect(Boolean(accountCookie?.httpOnly)).toBe(true);
  expect(String(resumeCookie?.value || "")).not.toBe(ownerKey);
  expect(String(accountCookie?.value || "")).not.toBe(ownerKey);

  const resumedStatusPromise = page.waitForResponse((response) => response.url().includes(`/api/public-site/cta/${cta.intake_id}`) && response.request().method() === "GET");
  const resumedWorkspacePromise = page.waitForResponse((response) => response.url().includes("/api/business-workspace/providers") && response.request().method() === "GET");
  const resumedDiscoveryPromise = page.waitForResponse((response) => response.url().includes("/api/business-workspace/discovery") && response.request().method() === "GET");
  await page.reload();

  const resumedStatusResponse = await resumedStatusPromise;
  expect(resumedStatusResponse.status()).toBe(200);
  const resumedStatus = await resumedStatusResponse.json();
  const resumedOwnerKey = resumedStatus?.owner_session?.api_key;
  expect(Boolean(typeof resumedOwnerKey === "string" && resumedOwnerKey.includes("."))).toBe(true);
  expect(resumedOwnerKey).not.toBe(ownerKey);

  const resumedWorkspaceResponse = await resumedWorkspacePromise;
  expect(resumedWorkspaceResponse.status()).toBe(200);
  const resumedWorkspace = await resumedWorkspaceResponse.json();
  expect(resumedWorkspace.scope_source).toBe("authenticated_owner_session");
  expect(resumedWorkspace.write_actions_enabled).toBe(false);

  const resumedDiscoveryResponse = await resumedDiscoveryPromise;
  expect(resumedDiscoveryResponse.status()).toBe(200);
  const resumedDiscovery = await resumedDiscoveryResponse.json();
  if (answeredDiscovery) {
    const restoredField = (resumedDiscovery.fields || []).find((field) => field.key === answeredDiscovery.fieldKey);
    expect(restoredField?.covered).toBe(true);
    expect(restoredField?.owner_asserted).toBe(true);
    await page.locator("details.discovery-known-facts").evaluate((node) => { node.open = true; });
    await expect(page.locator(".discovery-status.owner").filter({ hasText: "Со слов владельца" }).first()).toBeVisible();
  }

  await expect(page.getByRole("heading", { name: businessName, level: 1 })).toBeVisible();
  await expect(page.getByText(/Не удалось восстановить защищённый вход/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: new RegExp(providerTitle) })).toBeVisible();
  expect(await hasNoHorizontalOverflow(page)).toBe(true);
  expect(await persistentBrowserStateContains(page, ownerKey)).toBe(false);
  expect(await persistentBrowserStateContains(page, resumedOwnerKey)).toBe(false);

  await page.getByRole("button", { name: "Добавить бизнес" }).click();
  await expect(page.getByRole("heading", { name: /Подключите бизнес/ })).toBeVisible();
  const secondBusinessName = `${businessName} · Second`;
  await page.getByLabel("Название бизнеса").fill(secondBusinessName);
  await page.getByLabel("Email владельца").fill(email);
  await page.getByLabel("Сфера").fill("commerce");
  await page.getByLabel("Город").fill("Tallinn");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Сильнее продажи/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  const secondIntegration = page.locator("button.integration-card:not([disabled])").first();
  await secondIntegration.click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();
  const secondCtaPromise = page.waitForResponse((response) => response.url().includes("/api/public-site/cta/start") && response.request().method() === "POST");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const secondCtaResponse = await secondCtaPromise;
  expect(secondCtaResponse.status()).toBe(200);
  const secondCta = await secondCtaResponse.json();
  expect(secondCta.user_id).toBe(cta.user_id);
  expect(secondCta.tenant_id).not.toBe(cta.tenant_id);
  expect(secondCta.business_id).not.toBe(cta.business_id);
  expect(secondCta.owner_businesses).toHaveLength(2);

  const switcher = page.getByRole("combobox", { name: "Выбор бизнеса", exact: true });
  await expect(switcher).toBeVisible();
  await expect(switcher.locator("option")).toHaveCount(2);
  const switchStatusPromise = page.waitForResponse((response) => response.url().includes(`/api/public-site/cta/${cta.intake_id}`) && response.request().method() === "GET");
  await switcher.selectOption(cta.intake_id);
  expect((await switchStatusPromise).status()).toBe(200);
  await expect(page.getByRole("heading", { name: businessName, level: 1 })).toBeVisible();

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Мои бизнесы" })).toBeVisible();
  await expect(page.getByRole("button", { name: `Открыть бизнес ${businessName}`, exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: `Открыть бизнес ${secondBusinessName}`, exact: true })).toBeVisible();
  // Phase 18: donor cockpit settings -> authenticated BusinessAIOS owner profile,
  // stored in the same intake ledger and visible after session restoration.
  await page.getByRole("button", { name: `Открыть бизнес ${businessName}`, exact: true }).click();
  const settingsPanel = page.locator('section[aria-labelledby="business-settings-title"]');
  await expect(settingsPanel.getByRole("heading", { name: "Настройки" })).toBeVisible();
  await expect(settingsPanel.getByLabel("Название бизнеса")).toHaveValue(businessName);
  const renamedBusiness = `${businessName} · Settings`;
  await settingsPanel.getByLabel("Название бизнеса").fill(renamedBusiness);
  await settingsPanel.getByLabel("Описание деятельности").fill("Owner settings browser journey");
  await settingsPanel.getByLabel("Часовой пояс").selectOption("Europe/Moscow");
  const settingWrite = page.waitForResponse((response) =>
    response.url().includes("/api/business-workspace/settings") && response.request().method() === "POST");
  await settingsPanel.getByRole("button", { name: "Сохранить настройки" }).click();
  const settingReceipt = await settingWrite;
  expect(settingReceipt.status()).toBe(200);
  const saved = await settingReceipt.json();
  expect(saved.business_name).toBe(renamedBusiness);
  expect(saved.revision).toBe(1);
  await expect(page.getByRole("heading", { name: renamedBusiness, level: 1 })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: renamedBusiness, level: 1 })).toBeVisible();
  await expect(settingsPanel.getByLabel("Описание деятельности")).toHaveValue("Owner settings browser journey");
  await page.goto("/");
  await expect(page.getByRole("button", { name: `Открыть бизнес ${renamedBusiness}`, exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: `Открыть бизнес ${secondBusinessName}`, exact: true })).toBeVisible();
  expect(await hasNoHorizontalOverflow(page)).toBe(true);
});


test("owner can create a protected workspace without selecting any integration", async ({ page }, testInfo) => {
  const identity = projectIdentity(testInfo.project.name + "-without-provider");
  // Use real canonical discovery data but control when it expands the earlier
  // part of the workspace. Selection cannot rely on browser scroll anchoring.
  let releaseDiscovery;
  const discoveryHeld = new Promise((resolve) => { releaseDiscovery = resolve; });
  let discoveryFetched;
  const discoveryReady = new Promise((resolve) => { discoveryFetched = resolve; });
  await page.route("**/api/business-workspace/discovery", async (route) => {
    const response = await route.fetch();
    discoveryFetched(response.status());
    await discoveryHeld;
    await route.fulfill({ response });
  });
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill(identity.businessName);
  await page.getByLabel("Email владельца").fill(identity.email);
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await expect(page.getByText(/Можно продолжить без источников/)).toBeVisible();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();
  const created = page.waitForResponse((response) =>
    response.url().includes("/api/public-site/cta/start") && response.request().method() === "POST");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const response = await created;
  expect(response.status()).toBe(200);
  const payload = await response.json();
  expect(payload?.owner_session?.api_key).toBeTruthy();
  expect(payload?.user_functionality?.selected_providers).toEqual([]);
  expect(payload?.write_actions_enabled).toBe(false);
  await expect(page.getByRole("heading", { name: identity.businessName, level: 1 })).toBeVisible();
  await expect(page.getByText(/Следующий шаг: подключить выбранный источник/)).toBeVisible();
  const telegramRow = page.locator("#connections-panel button.connection-row").filter({ hasText: "Telegram Bot" });
  await expect(telegramRow).toBeEnabled();
  const connectionFlow = page.locator("#connection-flow");
  try {
    expect(await discoveryReady).toBe(200);
    // Finish unrelated initial loads; only the real discovery response remains
    // withheld so the test addresses a shift during the intended gesture.
    await expect(page.getByText("Восстанавливаем кабинет и проверяем подключения…")).toHaveCount(0);
    await expect(page.locator("#owner-start-title").locator("../..").getByText("Только подтверждённые факты")).toBeVisible();
    await page.evaluate(() => { document.documentElement.style.overflowAnchor = "none"; });
    await telegramRow.scrollIntoViewIfNeeded();
    const before = await telegramRow.boundingBox();
    expect(before).toBeTruthy();
    const x = before.x + before.width / 2, y = before.y + before.height / 2;
    // Record the actual pointer target, not a synthetic click on the locator.
    await page.evaluate(() => { window.__connectionDown = ""; document.addEventListener("pointerdown", (event) => { window.__connectionDown = event.target.closest(".connection-row")?.querySelector("strong")?.textContent || ""; }, { once: true, capture: true }); });
    await page.mouse.move(x, y);
    await page.mouse.down();
    expect(await page.evaluate(() => window.__connectionDown)).toBe("Telegram Bot");
    releaseDiscovery();
    await expect(page.locator("[data-discovery-field-key]").first()).toBeVisible();
    const after = await telegramRow.boundingBox();
    expect(Math.abs(after.y - before.y)).toBeGreaterThan(1);
    await page.mouse.up();
    await expect(connectionFlow.getByRole("heading", { name: "Telegram Bot", exact: true })).toBeInViewport();
    await expect(telegramRow).toHaveAttribute("aria-current", "true");
    await expect(connectionFlow.getByRole("button", { name: "Подключить для чтения" })).toBeVisible();
  } finally { releaseDiscovery(); }
  // Moving the physical pointer outside its original target cancels selection.
  const maxRow = page.locator("#connections-panel button.connection-row").filter({ has: page.getByText("MAX", { exact: true }) });
  await expect(maxRow).toBeEnabled();
  await maxRow.scrollIntoViewIfNeeded();
  const maxBox = await maxRow.boundingBox();
  await page.mouse.move(maxBox.x + maxBox.width / 2, maxBox.y + maxBox.height / 2);
  await page.mouse.down();
  await page.mouse.move(1, 1);
  await page.mouse.up();
  await expect(telegramRow).toHaveAttribute("aria-current", "true");
  // Ordinary clicks and keyboard activation retain the existing selection path.
  await maxRow.click();
  await expect(connectionFlow.getByRole("heading", { name: "MAX", exact: true })).toBeInViewport();
  await telegramRow.focus();
  await telegramRow.press("Enter");
  await expect(connectionFlow.getByRole("heading", { name: "Telegram Bot", exact: true })).toBeInViewport();
  await expect(connectionFlow.getByRole("button", { name: "Подключить для чтения" })).toBeVisible();
  expect(await hasNoHorizontalOverflow(page)).toBe(true);
});
