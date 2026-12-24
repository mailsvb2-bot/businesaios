import { expect, test } from "@playwright/test";

// UI contract fixture when running the canonical five-browser matrix.
// The same scenario can run against the actual API with only its public
// provider HTTP transport substituted; no paid or live commercial action.
test("owner reads scoped public market evidence without inventing buyer demand", async ({ page }, info) => {
  const slug = info.project.name.replace(/[^a-z0-9]/gi, "-").toLowerCase();
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill("Market observation " + slug);
  await page.getByLabel("Email владельца").fill("market-" + slug + "@example.test");
  await page.getByLabel("Сфера").fill("services");
  await page.getByLabel("Город").fill("Test");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();
  const response = page.waitForResponse(r => r.url().includes("/api/public-site/cta/start") && r.request().method() === "POST");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const ownerResponse = await response;
  expect(ownerResponse.status()).toBe(200);
  const owner = await ownerResponse.json();
  let requests = 0;
  let firstKey = null;
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") {
    await page.route("**/api/business-workspace/discovery/public-market-observations", async route => {
      const request = route.request();
      const body = request.postDataJSON();
      expect(request.headers()["x-api-key"]).toBe(owner.owner_session.api_key);
      expect(request.headers()["x-idempotency-key"]).toBeTruthy();
      expect(Object.keys(body).sort()).toEqual(["confirmed_public_query", "query"]);
      expect(body.confirmed_public_query).toBe(true);
      requests++;
      if (body.query === "appointment scheduling") {
        if (firstKey === null) {
          firstKey = request.headers()["x-idempotency-key"];
          return route.abort("connectionreset"); // saved server response lost before owner saw it
        }
        expect(request.headers()["x-idempotency-key"]).toBe(firstKey);
      }
      if (body.query === "unavailable public project") return route.fulfill({ status: 502, json: { detail: "public_market_observation_unavailable" } });
      const empty = body.query === "empty public project";
      return route.fulfill({ status: 200, json: {
        tenant_id: owner.tenant_id, business_id: owner.business_id, query: body.query,
        provider: "github_open_products", status: "verified_observation",
        summary: { evidence_kind: "public_repository_activity", observed_at: "2026-12-23T21:00:00Z",
          observation_replayed: body.query === "appointment scheduling", matching_public_repositories: empty ? 0 : 1, sample_limited: false,
          interpretation: "developer activity, not buyers, sales or market size" },
        records: empty ? [] : [{ title: "example/appointments", url: "https://github.com/example/appointments",
          description: "Public project", stars: 12, forks: 3 }],
        observation_id: "verified-source-" + requests, commercial_action_executed: false, ad_spend: false
      } });
    });
  }
  const routeButton = page.getByRole("button", { name: "ИИ", exact: true });
  if (await routeButton.isVisible().catch(() => false)) await routeButton.click();
  const card = page.locator(".public-market-card");
  await expect(card).toBeVisible();
  await expect(card.getByText(/не число покупателей/)).toBeVisible();
  const button = card.getByRole("button", { name: "Получить рыночные наблюдения" });
  const input = card.getByLabel("Публичная тема поиска");
  const confirm = card.getByRole("checkbox");
  await expect(button).toBeDisabled();
  await input.fill("appointment scheduling");
  await expect(button).toBeDisabled();
  await confirm.check();
  await button.click();
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") {
    await expect(card.getByRole("alert")).toContainText("Повтор проверит тот же запрос");
    await expect(card.locator(".public-market-result")).toHaveCount(0);
    await button.click();
    await expect(card.getByText(/сохранённый результат/)).toBeVisible();
  }
  await expect(card.getByText("Подтверждённое наблюдение · GitHub")).toBeVisible();
  await expect(card.getByRole("link", { name: "example/appointments" })).toHaveAttribute("href", "https://github.com/example/appointments");
  await expect(card.getByText(/Звёзды: 12 · форки: 3/)).toBeVisible();
  await input.fill("empty public project");
  await expect(card.getByRole("link", { name: "example/appointments" })).toHaveCount(0);
  await expect(button).toBeDisabled();
  await confirm.check();
  await button.click();
  await expect(card.getByText(/Источник подтвердил пустую выборку/)).toBeVisible();
  await input.fill("unavailable public project");
  await confirm.check();
  await button.click();
  await expect(card.getByRole("alert")).toContainText("Источник не подтвердил наблюдение");
  await expect(card.locator(".public-market-result")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") expect(requests).toBe(4);
});
