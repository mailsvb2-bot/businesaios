import { expect, test } from "@playwright/test";

// Real onboarding verifies that an unprovisioned account has no calendar
// authority. The operational owner readback is a browser fixture; its
// authenticated HTTP and durable source are tested by Python integration.
test("owner publication calendar distinguishes unprovisioned accounts and manual status", async ({ page }, info) => {
  const suffix = info.project.name.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill("Publication calendar " + suffix);
  await page.getByLabel("Email владельца").fill("calendar-" + suffix + "@example.test");
  await page.getByLabel("Сфера").fill("education");
  await page.getByLabel("Город").fill("Amsterdam");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.locator("button.integration-card:not([disabled])").first().click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();
  const registration = page.waitForResponse(r => r.url().includes("/api/public-site/cta/start") && r.request().method() === "POST");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const account = await (await registration).json();
  const salesNav = page.getByRole("link", {name: "Продажи", exact: true});
  const openPanel = page.getByText("Открыть календарь публикаций", {exact: true});
  await expect(salesNav.or(openPanel)).toBeVisible();
  if (await salesNav.isVisible()) await salesNav.click();
  else await openPanel.click();
  const panel = page.getByRole("region", { name: "Календарь публикаций" });
  await expect(panel.getByText("Календарь доступен после подтверждения прав управления бизнесом.")).toBeVisible();
  expect((await page.request.get("/api/business-workspace/publications")).status()).toBe(401);
  let pageNo = 0, revoked = false;
  await page.route("**/api/business-workspace/publications?page=*", async route => {
    expect(route.request().method()).toBe("GET");
    expect(route.request().headers()["x-api-key"]).toBe(account.owner_session.api_key);
    if (revoked) return route.fulfill({ status: 403, json: { detail: "publication_business_access_denied" } });
    pageNo = Number(new URL(route.request().url()).searchParams.get("page"));
    const row = { pub_id: "pub-test-" + pageNo, title: pageNo ? "Старая публикация" : "Публикация А", body: "Текст для владельца",
      created_ms: 1000, channel: "vk", status: pageNo ? "cancelled" : "published", revision: 3, scheduled_ms: 2000, published_ms: pageNo ? null : 3000 };
    return route.fulfill({ json: { tenant_id: account.tenant_id, business_id: account.business_id,
      actor_id: account.user_id, business_timezone: "Europe/Moscow", publications: [row], has_next: !pageNo, due: 0, read_only: true, manage_command: "/posts" } });
  });
  await panel.getByRole("button", { name: "Обновить календарь" }).click();
  await panel.getByRole("button", { name: /Публикация А.*Отмечена владельцем/ }).click();
  await expect(panel.getByText("Текст для владельца")).toBeVisible();
  await expect(panel.getByText(/Часовой пояс: Europe\/Moscow/)).toBeVisible();
  await expect(panel.getByText(/Внешняя отправка не подтверждается/)).toBeVisible();
  await panel.getByRole("button", { name: "Далее" }).click();
  await expect(panel.getByRole("button", { name: /Старая публикация.*Отменена/ })).toBeVisible();
  expect(pageNo).toBe(1);
  revoked = true;
  await panel.getByRole("button", { name: "Обновить календарь" }).click();
  await expect(panel.getByText("Календарь доступен после подтверждения прав управления бизнесом.")).toBeVisible();
  await expect(panel.getByText("Старая публикация")).toHaveCount(0);
});
