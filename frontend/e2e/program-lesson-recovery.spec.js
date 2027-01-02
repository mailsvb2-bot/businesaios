import { expect, test } from "@playwright/test";

// Browser fixture for the existing approval/reconciliation boundary. Real
// onboarding runs against the isolated API. No provider send or paid I/O.
test("owner recovers an existing lesson approval without browser-local IDs or a duplicate send", async ({ page }, info) => {
  const suffix = info.project.name.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill("Lesson recovery " + suffix);
  await page.getByLabel("Email владельца").fill("lesson-recovery-" + suffix + "@example.test");
  await page.getByLabel("Сфера").fill("education");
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
  const reply = (route, value) => route.fulfill({ json: value });
  const program = { id: "program-recovery", title: "Курс с сохранённой отправкой", status: "active", access_mode: "free",
    lessons: [{ position: 1, title: "Урок после перезапуска", content_kind: "text", content_ref: "Материал" }, { position: 2, title: "Новый защищённый урок", content_kind: "text", content_ref: "Защищённый материал" }] };
  const enrollment = { id: "enrollment-recovery", customer_id: "customer-recovery", program_id: program.id, status: "awaiting_delivery",
    progress: [{ position: 1, status: "pending" }, { position: 2, status: "pending" }] };
  const outcomes = [];
  let providerAccepted = false, writes = 0;
  const checks = [];
  const secondChannel = info.project.name.includes("Chrome") ? "viber" : info.project.name === "chromium" ? "line" : "telegram";
  const secondProvider = { telegram: "telegram_bot", line: "line_messaging", viber: "viber_messaging" }[secondChannel];
  const secondCoordinate = { telegram: "chat_id", line: "to", viber: "receiver" }[secondChannel];
  const lessonBinding = { program_id: program.id, enrollment_id: enrollment.id, lesson_position: 2, channel: secondChannel };
  const freshPlan = { ...lessonBinding, provider_key: secondProvider, recipient: secondChannel === "telegram" ? "1001" : "1003", text: "Защищённый материал · код урока", status: "requires_owner_review_and_approval", action_type: "send_message@v1", execution_allowed: false };
  let submitted;
  let queueMode = "empty";
  const recoveredApprovalId = "approval-protected-lesson-2";
  await page.route("**/api/business-workspace/providers", async route => {
    if (route.request().method() !== "GET") throw Error("unexpected provider write");
    const response = await route.fetch();
    const data = await response.json();
    data.providers = data.providers.map(row => ["telegram_bot", "vk_messaging", secondProvider].includes(row.provider_key)
      ? { ...row, connected: true, write_supported: true, approval_required: true,
          bound_secret_fields: row.transport_binding?.live_required_secrets || [] } : row);
    return reply(route, data);
  });
  await page.route("**/api/control-plane/approvals/open?*", async route => {
    const owner=await ownerReady;
    if(!submitted||queueMode==="empty")return reply(route,{records:[],resume_candidates:[]});
    const row={approval_id:recoveredApprovalId,tenant_id:owner.tenant_id,status:"requested",metadata:{
      action_name:`provider.${secondProvider}.message_send`,decision_id:`api-command:${owner.tenant_id}:${submitted.actionId}`,
      approval_resume_context:{business_id:owner.business_id,provider_key:secondProvider,operation:"message_send",payload:{[secondCoordinate]:freshPlan.recipient,text:freshPlan.text}},
      approval_completion_context:{program_lesson:{...lessonBinding,recipient:freshPlan.recipient,
        ...(queueMode==="wrong-binding"?{enrollment_id:"different-enrollment"}:{})}}
    }};
    return reply(route,{records:queueMode==="ambiguous"?[row,{...row,approval_id:"second-ambiguous-approval"}]:[row],resume_candidates:[]});
  });
  await page.route("**/api/business-workspace/customers**", async route => { const owner = await ownerReady; return reply(route, { tenant_id: owner.tenant_id, business_id: owner.business_id, timeline: { available: true, entries: [] }, customers: [{
    customer_id: enrollment.customer_id, display_name: "Тестовый ученик", status: "active",
    identities: [{ channel: "telegram", status: "active", external_subject: "1001" },
      { channel: "vk", status: "active", external_subject: "1002" }, ...secondChannel === "telegram" ? [] : [{ channel: secondChannel, status: "active", external_subject: "1003" }]]
  }] }); });
  let draftMode = "initial", programMode = "normal";
  let releaseInitialDrafts, observeInitialDrafts, releaseProgramRead, observeProgramRead;
  const initialDraftsBlocked = new Promise(resolve => { releaseInitialDrafts = resolve; });
  const initialDraftsRequested = new Promise(resolve => { observeInitialDrafts = resolve; });
  const programReadBlocked = new Promise(resolve => { releaseProgramRead = resolve; });
  const programReadRequested = new Promise(resolve => { observeProgramRead = resolve; });
  const draftTitle = "Независимый сохранённый черновик";
  const foreignTitle = "Чужой черновик не должен появиться";
  await page.route("**/api/business-workspace/program-drafts", async route => {
    if (route.request().method() !== "GET") throw Error("unexpected draft mutation");
    const owner = await ownerReady;
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    if (draftMode === "initial") {
      observeInitialDrafts();
      await initialDraftsBlocked;
      return route.continue();
    }
    if (draftMode === "denied") return route.fulfill({ status: 403, json: { detail: "synthetic current owner denial" } });
    if (draftMode === "failed") return route.fulfill({ status: 503, json: { detail: "synthetic draft outage" } });
    return reply(route, { drafts: [{ ...program, id: "draft-independent", title: draftMode === "foreign" ? foreignTitle : draftTitle,
      status: "draft", revision: 1, tenant_id: owner.tenant_id,
      business_id: draftMode === "foreign" ? "another-business" : owner.business_id }] });
  });
  await page.route("**/api/business-workspace/programs", async route => {
    if (route.request().method() !== "GET") throw Error("unexpected program mutation");
    const owner = await ownerReady;
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    if (programMode === "blocked") { observeProgramRead(); await programReadBlocked; }
    if (programMode === "failed") return route.fulfill({ status: 503, json: { detail: "synthetic catalog outage" } });
    return reply(route, { programs: [{ ...program, title: programMode === "refreshed" ? program.title + " — обновлено" : program.title,
      tenant_id: owner.tenant_id, business_id: owner.business_id }] });
  });
  await page.route("**/api/business-workspace/programs/program-recovery/enrollments**", route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/lessons/2/send-plan")) return reply(route, freshPlan);
    if (path.endsWith("/provider-outcomes")) return reply(route, { outcomes });
    if (path.endsWith("/reconcile")) {
      const body = route.request().postDataJSON();
      if(path.includes("/lessons/2/")){
        expect(body).toEqual({channel:secondChannel,approval_id:recoveredApprovalId});
        return reply(route,{status:"awaiting_owner_approval",provider_accepted:false});
      }
      expect(body).toEqual({ channel: body.channel }); // no lost browser ID or fabricated receipt
      checks.push(body.channel);
      if (body.channel === "vk") return reply(route, { status: "approval_lookup_unconfirmed", provider_accepted: false });
      if (!providerAccepted) return reply(route, { status: "awaiting_owner_approval", provider_accepted: false });
      outcomes.push({ lesson_position: 1, status: "provider_accepted" });
      return reply(route, { status: "provider_accepted", provider_accepted: true, recipient_delivery_confirmed: false });
    }
    if (route.request().method() !== "GET") throw Error("unexpected enrollment mutation");
    return reply(route, { enrollments: [enrollment] });
  });
  await page.route("**/api/actions/execute", route => { writes++; submitted = { body: route.request().postDataJSON(), actionId: route.request().headers()["x-action-id"] }; return route.abort(); });
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  await ownerReady;
  const salesNav = page.getByRole("link", {name: "Продажи", exact: true});
  const openPanel = page.getByText("Открыть программы обучения", {exact: true});
  await expect(salesNav.or(openPanel)).toBeVisible();
  if (await salesNav.isVisible()) await salesNav.click();
  else await openPanel.click();
  const panel = page.getByRole("region", { name: "Программы обучения" });
  // Deterministic causality: the unrelated live draft projection cannot
  // complete until the owner actually sees the signed catalog.
  try {
    await initialDraftsRequested;
    await expect(panel.getByText(program.title, { exact: true })).toBeVisible();
    await expect(panel.getByText("Проверяем черновики…", { exact: true })).toBeVisible();
  } finally { releaseInitialDrafts(); }
  await expect(panel.getByText(/Зачислено: 1\./)).toBeVisible();
  const simple = panel.locator(".simple-lesson-send");
  const usesSimple = Boolean(await simple.count());
  const controls = usesSimple ? simple : panel;
  const verify = usesSimple ? controls.getByRole("button", { name: "4. Проверить результат", exact: true }) : panel.getByText(/^Урок 1: Урок после перезапуска/).locator("..").getByRole("button", { name: "Проверить подтверждение у провайдера", exact: true });
  const prepare = controls.getByRole("button", { name: usesSimple ? "3. Отправить на подтверждение" : "Подготовить урок 1 к отправке", exact: true });
  const channel = controls.getByRole("combobox", { name: usesSimple ? "Канал" : "Канал урока 1", exact: true });
  const pendingText = usesSimple ? "Ждёт вашего подтверждения в Центре действий." : "Ожидается подтверждение владельца.";
  await expect(channel).toHaveValue("telegram");
  if (!usesSimple) await expect(panel.getByLabel(/ID подтверждённого действия для урока 1/)).toHaveValue("");
  await expect(verify).toBeEnabled();
  await verify.click();
  await expect(controls.getByText(pendingText, { exact: true })).toBeVisible();
  await expect(prepare).toBeDisabled();
  await channel.selectOption("vk");
  await expect(prepare).toBeDisabled();
  await expect(controls.getByText(pendingText, { exact: true })).toHaveCount(0);
  await verify.click();
  await expect(controls.getByText(/В доступном архиве подтверждение не найдено/)).toBeVisible();
  await channel.selectOption("telegram");
  await expect(controls.getByText(pendingText, { exact: true })).toBeVisible();
  providerAccepted = true;
  await verify.click();
  if (usesSimple) {
    await expect(controls.getByText(/Провайдер принял сообщение\. Доставка адресату провайдером не подтверждена/)).toBeVisible();
    await expect(verify).toBeDisabled();
  } else {
    await expect(panel.getByText(/Провайдер принял сообщение; доставка адресату не доказана/)).toBeVisible();
    await expect(verify).toHaveCount(0);
  }
  expect(checks).toEqual(["telegram", "vk", "telegram"]);
  expect(writes).toBe(0);
  // A new protected lesson uses the same canonical send-message boundary,
  // but carries the enrolled recipient/material binding instead of a generic draft.
  if (usesSimple) {
    await simple.getByLabel("2. Урок").selectOption("2");
    await simple.getByRole("combobox", {name: "Канал", exact:true}).selectOption(secondChannel);
    await simple.getByRole("button", { name: "3. Отправить на подтверждение", exact: true }).click();
  } else {
    await panel.getByRole("combobox", {name: "Канал урока 2", exact:true}).selectOption(secondChannel);
    await panel.getByRole("button", { name: "Подготовить урок 2 к отправке", exact: true }).click();
  }
  await expect(page.getByText("Защищённый черновик урока", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Канал для действия")).toBeDisabled();
  await expect(page.getByRole("textbox", { name: "Сообщение", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Подготовить к отправке", exact: true }).click();
  await expect.poll(() => writes).toBe(1);
  expect(submitted.actionId).toBe("program-" + enrollment.id + "-2");
  expect(submitted.body.payload.track_payload._program_lesson).toEqual(lessonBinding);
  expect(submitted.body.payload.text).toBe(freshPlan.text);
  expect(submitted.body.payload.provider_key).toBe(secondProvider);
  expect(submitted.body.payload[secondCoordinate]).toBe(freshPlan.recipient);
  const refreshQueue=page.getByRole("button",{name:"Обновить очередь",exact:true});
  await expect(refreshQueue).toBeVisible();
  for(const mode of ["ambiguous","wrong-binding"]){
    queueMode=mode;await refreshQueue.click();
    await expect(page.getByText(/Неопределённый запрос остаётся заблокированным/)).toBeVisible();
    await expect(page.getByText("Защищённый черновик урока",{exact:true})).toBeVisible();
    await expect(page.getByLabel("Канал для действия")).toBeDisabled();
    expect(writes).toBe(1);
  }
  queueMode="exact";await refreshQueue.click();
  await expect(page.getByText("Действие уже найдено в очереди подтверждений. Повторная подготовка не нужна.")).toBeVisible();
  await expect(page.getByText("Защищённый черновик урока",{exact:true})).toHaveCount(0);
  await expect(page.getByLabel("Канал для действия")).toBeEnabled();
  const verifySecond=usesSimple?simple.getByRole("button",{name:"4. Проверить результат",exact:true}):panel.getByText(/^Урок 2: Новый защищённый урок/).locator("..").getByRole("button",{name:"Проверить подтверждение у провайдера",exact:true});
  await verifySecond.click();await expect(panel.getByText(pendingText,{exact:true})).toBeVisible();
  expect(writes).toBe(1);

  // Reverse ordering: a valid draft must be visible while the catalog GET is
  // still blocked. Then independently fail each resource and reject a foreign
  // draft; never display either as an empty successful list.
  const refresh = panel.getByRole("button", { name: "Обновить каталог", exact: true });
  draftMode = "valid"; programMode = "blocked";
  await refresh.click();
  try {
    await programReadRequested;
    await expect(panel.getByText(draftTitle, { exact: true })).toBeVisible();
    await expect(panel.getByText("Проверяем опубликованные программы…", { exact: true })).toBeVisible();
  } finally { releaseProgramRead(); }
  await expect(refresh).toBeEnabled();
  draftMode = "failed"; programMode = "refreshed";
  await refresh.click();
  await expect(panel.getByText(program.title + " — обновлено", { exact: true })).toBeVisible();
  await expect(panel.getByRole("alert").filter({ hasText: "Не удалось загрузить черновики:" })).toBeVisible();
  await expect(panel.getByText(draftTitle, { exact: true })).toHaveCount(0);
  await expect(panel.getByText("Черновиков пока нет.", { exact: true })).toHaveCount(0);
  await expect(refresh).toBeEnabled();
  draftMode = "valid"; programMode = "failed";
  await refresh.click();
  await expect(panel.getByText(draftTitle, { exact: true })).toBeVisible();
  await expect(panel.getByRole("alert").filter({ hasText: "Не удалось загрузить программы:" })).toBeVisible();
  await expect(panel.getByText(program.title + " — обновлено", { exact: true })).toHaveCount(0);
  await expect(panel.getByText("Программ пока нет.", { exact: true })).toHaveCount(0);
  await expect(refresh).toBeEnabled();
  draftMode = "foreign"; programMode = "normal";
  await refresh.click();
  await expect(panel.getByText(program.title, { exact: true })).toBeVisible();
  await expect(panel.getByRole("alert").filter({ hasText: "Некорректный список текущего бизнеса." })).toBeVisible();
  await expect(panel.getByText(foreignTitle, { exact: true })).toHaveCount(0);
  await expect(refresh).toBeEnabled();
  draftMode = "denied";
  await refresh.click();
  await expect(panel.getByRole("alert").filter({ hasText: "Доступ к программам текущего бизнеса не подтверждён." })).toBeVisible();
  await expect(panel.getByText(program.title, { exact: true })).toHaveCount(0);
  await expect(panel.getByText(draftTitle, { exact: true })).toHaveCount(0);
  expect(writes).toBe(1);
});
