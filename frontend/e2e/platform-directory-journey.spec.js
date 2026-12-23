import { expect, test } from "@playwright/test";

test("platform directory search is scoped, audited and cleared on revocation", async ({ page }) => {
  let revoked = false;
  await page.route("**/api/control-plane/admin/directory", async route => {
    const req = route.request();
    expect(req.method()).toBe("POST");
    expect(Object.keys(req.postDataJSON()).sort()).toEqual(["limit", "query", "query_kind"]);
    expect(req.url()).not.toContain("member-7");
    if (revoked || req.headers()["x-api-key"] !== "operator-key") return route.fulfill({ status: 403, json: { detail: "platform_scope_required" } });
    return route.fulfill({ json: { scope: "registered_active_tenants", audit_id: "dir-proof", truncated: true,
       matches: [{tenant_id:"t1",business_id:"b1",business_name:"Студия",business_status:"active",active_member_count:2,active_owner_count:1,
                  matched_user_id:"member-7",matched_roles:[],matched_membership_status:"revoked"}] } });
  });
  await page.goto("/?directory_console=1");
  await expect(page.getByRole("heading", { name: "Справочник организаций" })).toBeVisible();
  await page.getByLabel("Ключ доступа оператора").fill("owner-key");
  await page.getByLabel("Тип поиска").selectOption("user_id");
  await page.getByLabel("Запрос", {exact:true}).fill("member-7");
  await page.getByRole("button", {name:"Найти"}).click();
  await expect(page.getByRole("alert")).toContainText("Доступ");
  await expect(page.getByRole("region",{name:"Результаты поиска"})).toHaveCount(0);
  await page.getByLabel("Ключ доступа оператора").fill("operator-key");
  await page.getByRole("button", {name:"Найти"}).click();
  await expect(page.getByText("Студия",{exact:true})).toBeVisible();
  await expect(page.getByText(/Роли отозваны/)).toBeVisible();
  await expect(page.getByText(/Аудит: dir-proof/)).toBeVisible();
  await expect(page.getByText(/Показаны первые 20/)).toBeVisible();
  revoked = true;
  await page.getByRole("button", {name:"Найти"}).click();
  await expect(page.getByRole("alert")).toContainText("Доступ");
  await expect(page.getByText("Студия",{exact:true})).toHaveCount(0);
  await expect(page.getByLabel("Ключ доступа оператора")).toHaveValue("");
  const storage = await page.evaluate(() => JSON.stringify([localStorage,sessionStorage]));
  expect(storage).not.toContain("operator-key");
  expect(storage).not.toContain("member-7");
});
