import { expect, test } from "@playwright/test";

// Browser contract fixture; the authenticated backend/SQLite proof is separate.
test("owner requests and two account holders independently confirm access without merging", async ({ page, context }, info) => {
  const suffix = info.project.name.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill("Account review " + suffix);
  await page.getByLabel("Email владельца").fill("account-review-" + suffix + "@example.test");
  await page.getByLabel("Сфера").fill("services");
  await page.getByLabel("Город").fill("Amsterdam");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.locator("button.integration-card:not([disabled])").first().click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();
  const ownerReady = page.waitForResponse(response => response.url().includes("/api/public-site/cta/start") &&
    response.request().method() === "POST").then(async response => {
    expect(response.status()).toBe(200);
    return response.json();
  });
  const fingerprint = "a".repeat(64);
  const plan = { source_user_id: "42", target_user_id: "43", source_roles: ["operator"], target_roles: ["operator"],
    proposed_role_expansion: [], blockers: ["ownership_not_verified", "platform_account_merge_authority_missing"],
    preview_fingerprint: fingerprint, read_only: true, can_apply: false };
  let reviewId, active = true, teamReads = 0;
  let releaseTeam, releaseCatalog, releaseFinalTeam;
  const firstTeamPending = new Promise(resolve => { releaseTeam = resolve; });
  const catalogPending = new Promise(resolve => { releaseCatalog = resolve; });
  const finalTeamPending = new Promise(resolve => { releaseFinalTeam = resolve; });
  // Hold a real owner catalogue response until the disclosure's first
  // request is in flight: its parent will then render while the control
  // is mounted, with the original owner key and without a second GET.
  await context.route("**/api/business-workspace/providers", async route => {
    const response = await route.fetch();
    await catalogPending;
    await route.fulfill({ response });
  }, { times: 1 });
  const catalogRead = page.waitForResponse(response => new URL(response.url()).pathname === "/api/business-workspace/providers" &&
    response.request().method() === "GET");
  const confirmed = new Set();
  const withdrawn = new Set();
  await context.route("**/api/business-workspace/team", async route => {
    const owner = await ownerReady;
    expect(route.request().method()).toBe("GET");
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    const request = ++teamReads;
    await (request === 1 ? firstTeamPending : request === 2 ? finalTeamPending : Promise.resolve());
    return route.fulfill({ json: {tenant_id: owner.tenant_id, business_id: owner.business_id, actor_id: owner.user_id,
      staff: [], grantable_roles: ["operator"], permissions: [], change_endpoint: "/actions/execute",
      change_actions: {role:"admin_set_role@v1"}} });
  });
  await context.route("**/api/business-workspace/team/account-consolidation?*", async route => {
    const owner = await ownerReady;
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    expect(new URL(route.request().url()).searchParams.get("source_user_id")).toBe("42");
    expect(new URL(route.request().url()).searchParams.get("target_user_id")).toBe("43");
    return route.fulfill({ json: plan });
  });
  await context.route("**/api/business-workspace/team/account-consolidation/review", async route => {
    const owner = await ownerReady;
    const body = route.request().postDataJSON();
    const key = route.request().headers()["x-api-key"];
    const ownerKey = owner.owner_session.api_key;
    const actor = key === "participant-one-key" ? "42" : key === "participant-two-key" ? "43" : "";
    if (body.action === "request") {
      expect(key).toBe(ownerKey);
      expect(body.preview_fingerprint).toBe(fingerprint);
      expect(body.review_id).toMatch(/^[a-f0-9]{32}$/);
      reviewId = body.review_id;
    } else {
      expect(body.review_id).toBe(reviewId);
    }
    const result = {...plan, review_id: reviewId, review_valid: active, expires_at_ms: Date.now()+1000,
      confirmed_account_ids: active ? [...confirmed] : [], withdrawn_account_ids: [...withdrawn], both_accounts_confirmed: active && confirmed.size === 2};
    if (["request", "status"].includes(body.action)) {
      expect(key).toBe(ownerKey);
      return route.fulfill({json: result});
    }
    if (!actor) return route.fulfill({status:403, json:{detail:"self_authenticated_user_required"}});
    if (body.action === "withdraw") {
      expect(body.preview_fingerprint).toBe(fingerprint);
      withdrawn.add(actor); active = false;
    }
    if (body.action === "confirm") {
      expect(body.preview_fingerprint).toBe(fingerprint);
      expect(Object.keys(body).sort()).toEqual(["action", "preview_fingerprint", "review_id"]);
      confirmed.add(actor);
    }
    return route.fulfill({json:{source_user_id:"42",target_user_id:"43",review_id:reviewId,
      review_valid:active,preview_fingerprint:fingerprint,can_apply:false,self_confirmed:active && confirmed.has(actor),self_withdrawn:withdrawn.has(actor)}});
  });
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  await ownerReady;
  const admin = page.getByRole("region", {name: "Управление и диагностика кабинета"});
  await expect(admin).toBeVisible();
  expect(teamReads).toBe(0);
  const disclosure = admin.getByRole("button", {name: "Открыть команду и роли", exact: true});
  const team = admin.getByRole("region", {name: "Команда и роли"});
  await expect(disclosure).toHaveAttribute("aria-expanded", "false");
  await expect(team).toHaveCount(0);
  const teamRead = page.waitForResponse(response => new URL(response.url()).pathname === "/api/business-workspace/team" &&
    response.request().method() === "GET");
  try {
    await disclosure.click();
    await expect(disclosure).toHaveAttribute("aria-expanded", "true");
    await expect.poll(() => teamReads).toBe(1);
    releaseCatalog();
    expect((await catalogRead).status()).toBe(200);
    await disclosure.press("Space");
    await expect(disclosure).toHaveAttribute("aria-expanded", "false");
    await expect(team).toHaveCount(0);
    await disclosure.press("Enter");
    await expect(disclosure).toHaveAttribute("aria-expanded", "true");
    expect(teamReads).toBe(1);
  } finally { releaseCatalog(); releaseTeam(); }
  expect((await teamRead).status()).toBe(200);
  expect(teamReads).toBe(1);
  await expect(team.getByLabel("Исходный ID")).toBeVisible();
  await page.getByLabel("Исходный ID").fill("42");
  await page.getByLabel("Целевой ID").fill("43");
  await disclosure.click();
  await expect(team).toHaveCount(0);
  await disclosure.press("Enter");
  await expect(team.getByLabel("Исходный ID")).toHaveValue("42");
  await expect(team.getByLabel("Целевой ID")).toHaveValue("43");
  expect(teamReads).toBe(1);
  await page.getByRole("button", { name: "Проверить последствия" }).click();
  await page.getByRole("button", {name:"Запросить подтверждения двух аккаунтов"}).click();
  await expect(page.getByText("Подтверждено: 0 из 2")).toBeVisible();
  expect(await page.getByRole("link",{name:"личное подтверждение"}).getAttribute("href")).toBe("?account_review=1");
  const participant = await context.newPage();
  await participant.goto("/?account_review=1");
  await participant.getByLabel("Код проверки").fill(reviewId);
  await participant.getByLabel("Личный ключ доступа").fill("owner-or-alien-key");
  await participant.getByRole("button",{name:"Проверить запрос"}).click();
  await expect(participant.getByRole("alert")).toBeVisible();
  await expect(participant.getByLabel("Личный ключ доступа")).toHaveValue("");
  for (const key of ["participant-one-key", "participant-two-key"]) {
    await participant.getByLabel("Личный ключ доступа").fill(key);
    await participant.getByRole("button",{name:"Проверить запрос"}).click();
    await participant.getByRole("button",{name:"Подтверждаю доступ к своему аккаунту"}).click();
    await expect(participant.getByText("Ваше подтверждение сохранено.")).toBeVisible();
    const state = await participant.evaluate(() => JSON.stringify([localStorage, sessionStorage]));
    expect(state).not.toContain(key);
    expect(state).not.toContain(reviewId);
    await page.getByRole("button",{name:"Обновить подтверждения"}).click();
    await expect(page.getByText(`Подтверждено: ${confirmed.size} из 2`)).toBeVisible();
  }
  expect(confirmed.size).toBe(2);
  await expect(page.getByText(/Объединение не выполняется/)).toBeVisible();
  await expect(page.getByText("/accountreview " + reviewId, {exact: true})).toBeVisible();
  await participant.getByRole("button",{name:"Отказаться или отозвать подтверждение"}).click();
  await expect(participant.getByText("Ваше подтверждение отозвано.")).toBeVisible();
  await page.getByRole("button",{name:"Обновить подтверждения"}).click();
  await expect(page.getByText("Участник отозвал подтверждение. Нужна новая проверка.")).toBeVisible();
  await participant.getByRole("button",{name:"Очистить доступ"}).click();
  await expect(participant.getByLabel("Код проверки")).toHaveValue("");
  active = false;
  await page.getByRole("button",{name:"Обновить подтверждения"}).click();
  await expect(page.getByText("Участник отозвал подтверждение. Нужна новая проверка.")).toBeVisible();
  await participant.close();
  // Leave the owner while a fresh protected GET is pending. Releasing the
  // old response must not bring back its previous private screen or draft.
  const finalTeamRead = page.waitForResponse(response => new URL(response.url()).pathname === "/api/business-workspace/team" &&
    response.request().method() === "GET");
  try {
    await team.getByRole("button", {name: "Обновить", exact: true}).click();
    await expect.poll(() => teamReads).toBe(2);
    await page.getByRole("button", {name: "Добавить бизнес"}).click();
    await expect(admin).toHaveCount(0);
  } finally { releaseFinalTeam(); }
  expect((await finalTeamRead).status()).toBe(200);
  await expect(page.getByLabel("Название бизнеса")).toBeVisible();
  await expect(admin).toHaveCount(0);
  expect(teamReads).toBe(2);
});
