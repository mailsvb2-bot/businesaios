import { expect, test } from "@playwright/test";

// Browser contract fixture only; the SQLite import and native inbound owner
// and real customer-card projection are tested together in Python.
test("owner sees imported history only for the selected customer without overwriting current work", async ({ page }) => {
  const tenant_id = "fixture-tenant", business_id = "fixture-business";
  const customers = [
    { customer_id: "a", display_name: "Анна", status: "active", identities: [{ identity_id: "ia", channel: "vk", external_subject: "77" }] },
    { customer_id: "b", display_name: "Борис", status: "active", identities: [{ identity_id: "ib", channel: "max", external_subject: "78" }] }
  ];
  const pending = [];
  let aRequests = 0;
  let receivedB = false;
  const response = (name, history, next_action) => ({
    tenant_id, business_id, customers, timeline: { available: true, entries: [] },
    sales: { available: true, leads: [{ lead_id: "lead-" + name, name, channel: "vk", stage: "engaged",
      stage_label: "контакт установлен", closed: false, confirmed_result: null, owner: "",
      next_action, notes: [], imported_history: history }, {lead_id:"closed-" + name,name:"Закрыто "+name,channel:"vk",stage:"won",
      stage_label:"купил",closed:true,confirmed_result:null,recorded_result:"won",notes:[]}] }
  });
  const reply = (route, body) => route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if(path.endsWith("/public-site/cta/fixture")) return reply(route, {
      ok: true, tenant_id, business_id, intake_id: "fixture", onboarding_status: "ready",
      business_profile: { business_name: "Тестовый бизнес" }, integration_plan: [],
      owner_session: { api_key: "synthetic-only" }, owner_businesses: []
    });
    if(path.endsWith("/business-workspace/customers")) {
      const cid = url.searchParams.get("customer_id");
      if(!cid) return reply(route, { tenant_id, business_id, customers });
      if(cid === "b") {
        receivedB = true;
        return reply(route, response("Борис", "История ClientPlatform: прежняя запись Бориса", "Текущий шаг Бориса"));
      }
      if(cid === "a") {
        aRequests++;
        const old = aRequests === 1;
        await new Promise(resolve => pending.push(resolve));
        return reply(route, response("Анна", old ? "Устаревший ответ Анны" : "История ClientPlatform: прежний контакт Анны", "Текущий шаг Анны"));
      }
      throw Error("Unexpected customer");
    }
    if (route.request().method() === "POST" && ["/api/business-memory/summary", "/api/business-memory/recent-runs"].includes(path)) return reply(route, {});
    if(route.request().method() !== "GET") throw Error("Unexpected method " + route.request().method() + " " + path);
    if (path.endsWith("/business-workspace/providers")) return reply(route, { tenant_id, business_id, providers: [], capabilities: [] });
    if (path.endsWith("/control-plane/approvals/open")) return reply(route, { records: [], resume_candidates: [] });
    if (path.endsWith("/public-site/integrations")) return reply(route, { items: [] });
    // Unrelated optional surfaces are disabled in this isolated owner fixture.
    return route.fulfill({ status:404, contentType:"application/json", body:JSON.stringify({detail:"fixture_disabled"}) });
  });
  await page.goto("/?intake_id=fixture#/customers");
  await expect(page.getByRole("button", { name: /Анна.*vk/i })).toBeVisible();
  await expect.poll(() => pending.length).toBe(1);
  await page.getByRole("button", { name: /Борис.*max/i }).click();
  await expect(page.getByText("История ClientPlatform: прежняя запись Бориса", {exact:true})).toBeVisible();
  expect(receivedB).toBeTruthy();
  await page.getByRole("button", { name: /Анна.*vk/i }).click();
  await expect.poll(() => pending.length).toBe(2);
  await expect(page.getByText("История ClientPlatform: прежняя запись Бориса", {exact:true})).toHaveCount(0);
  pending[1]();
  await expect(page.getByText("История ClientPlatform: прежний контакт Анны", {exact:true})).toBeVisible();
  await expect(page.getByText("Следующий шаг: Текущий шаг Анны", {exact:true})).toBeVisible();
  const oldResponse = page.waitForResponse(r => r.url().includes("customer_id=a"));
  pending[0]();
  await (await oldResponse).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByText("Устаревший ответ Анны", {exact:true})).toHaveCount(0);
  await expect(page.getByText("История ClientPlatform: прежний контакт Анны", {exact:true})).toBeVisible();
  await expect(page.getByText("Отмечено в CRM: сделка выиграна; платёж не проверен", {exact:true})).toBeVisible();
  await expect(page.getByText("Подтверждённый результат: оплата получена", {exact:true})).toHaveCount(0);
});
