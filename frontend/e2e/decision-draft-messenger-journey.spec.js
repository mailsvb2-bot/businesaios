import { expect, test } from "@playwright/test";
import { spawnSync } from "node:child_process";
import path from "node:path";

// Keep the isolated writer quiet without forwarding even zero-byte child
// output into Playwright reporters. Any actual output or subprocess failure
// remains a hard fixture failure, without exposing its contents.
function requireQuietFixture(result) {
  if (result.error || result.signal !== null || result.status !== 0 ||
    !Buffer.isBuffer(result.stdout) || result.stdout.length !== 0 ||
    !Buffer.isBuffer(result.stderr) || result.stderr.length !== 0) {
    throw new Error("isolated ledger fixture must succeed without process output");
  }
}

// Real owner session and persisted canonical ledger readback. Only upstream
// decision generation/provider connection capabilities are synthetic; no send.
test("owner reviews exact messenger draft without silently substituting another recipient", async ({ page }, info) => {
  const slug = info.project.name.replace(/[^a-z0-9]/gi, "-").toLowerCase();
  const runPrefix = `draft-messenger-${slug}-${Date.now()}`;
  const runtimeRoot = String(info.config.metadata.isolatedRuntimeRoot);
  const ledgerRoot = path.resolve(runtimeRoot,"runtime");
  if (process.env.BUSINESAIOS_HEADLESS_ROOT && path.resolve(process.env.BUSINESAIOS_HEADLESS_ROOT) !== ledgerRoot) throw Error("headless fixture must remain in isolated runtime");
  const python = process.env.BAIOS_E2E_PYTHON || "python";
  let owner, draftMode = "line", sequence = 0, writes = 0, catalogRequests = 0, optionalReads;
  const optionalRequests=[];
  page.on("request",r=>{if(r.method()==="GET"&&/\/business-workspace\/(sales-sources|communications)$/.test(r.url()))optionalRequests.push(new URL(r.url()).pathname.split("/").at(-1));});
  let releaseCatalog, markCatalogHeld;
  const catalogGate = new Promise(resolve => { releaseCatalog = resolve; });
  const catalogHeld = new Promise(resolve => { markCatalogHeld = resolve; });
  const target = {line:{channel:"line",to:"U-exact-fixture"},unknown:{channel:"wechat",recipient:"not-a-telegram-id"},whatsapp:{channel:"whatsapp",to:"79990000001"}};
  const persist = (runId, business, payload) => requireQuietFixture(spawnSync(python,["-c",`import json,sys; from pathlib import Path; from execution.headless_ledger import FileHeadlessLedger, LedgerRecord; root,run,tenant,business,payload=sys.argv[1:]; FileHeadlessLedger(Path(root)/'headless_ledger').write(LedgerRecord(run,run,business,tenant,'fixture',False,'blocked_by_policy',1,{}, {}, {'step_artifacts':[{'decision_id':'decision-1','action_id':'action-1','action_type':'send_message@v1','status':'blocked_by_policy','operator_required':True,'executed':False,'verified':False,'payload':json.loads(payload)}]}))`,ledgerRoot,runId,owner.tenant_id,business,JSON.stringify({...payload,text:"Черновик для проверки"})],{cwd:path.resolve(".."),timeout:15000,stdio:["ignore","pipe","pipe"]}));
  await page.route("**/api/business-workspace/providers", async route => {
    const initial = ++catalogRequests === 1;
    const response = await route.fetch(); const data = await response.json();
    if(initial){optionalReads=data.optional_reads;expect(typeof optionalReads?.sales_sources).toBe("boolean");expect(typeof optionalReads?.communications).toBe("boolean");}
    data.providers = data.providers.map(row=>["telegram_bot","line_messaging","whatsapp_cloud"].includes(row.provider_key)
      ? {...row,connected:true,write_supported:true,approval_required:true,bound_secret_fields:row.transport_binding?.live_required_secrets||[]} : row);
    // Guarantee the signed handoff starts before its initial catalog is ready.
    if (initial) { markCatalogHeld(); await catalogGate; }
    return route.fulfill({json:data});
  });
  await page.route("**/api/business-workspace/customers**", route=>route.fulfill({json:{tenant_id:owner.tenant_id,business_id:owner.business_id,timeline:{available:true,entries:[]},customers:[{customer_id:"unrelated",display_name:"Другой клиент",status:"active",identities:[{channel:"telegram",status:"active",external_subject:"99999"}]}]}}));
  await page.route("**/api/goals/execute", async route=>{
    const runId = `${runPrefix}-${++sequence}`;
    persist(runId,owner.business_id,target[draftMode]);
    return route.fulfill({json:{run_id:runId,steps:[{action:"send_message@v1",decision_id:"decision-1",action_id:"action-1",status:"blocked_by_policy",executed:false,verified:false}]}});
  });
  await page.route("**/api/actions/execute", route=>{writes++; return route.abort();});
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill("Draft proof "+slug);
  await page.getByLabel("Email владельца").fill("draft-proof-"+slug+"@example.test");
  await page.getByLabel("Сфера").fill("services"); await page.getByLabel("Город").fill("Test");
  await page.getByRole("button",{name:/Продолжить/}).click();
  await page.getByRole("button",{name:/Больше клиентов/}).click();
  await page.getByRole("button",{name:/Продолжить/}).click();
  await page.getByRole("button",{name:/Продолжить/}).click();
  await page.getByRole("button",{name:/Советник/}).click();
  const registration = page.waitForResponse(r=>r.url().includes("/api/public-site/cta/start")&&r.request().method()==="POST");
  await page.getByRole("button",{name:/Создать мой ClientPlatform/}).click();
  const registered=await registration; expect(registered.status()).toBe(200); owner=await registered.json();
  await catalogHeld;
  const headings = page.getByRole("button",{name:"Перейти к анализу и памяти"});
  const goal = page.getByRole("button",{name:"Разобрать цель",exact:true});
  const actionCenter = page.getByRole("region",{name:"Центр действий"});
  // Seed the existing memory owner in this isolated run, then use an actual
  // signed API read and the actual rendered page (not a mocked memory result).
  const memoryGoal = "Synthetic verified memory " + slug;
  requireQuietFixture(spawnSync(python,["-c",`import sys; from pathlib import Path; from application.memory.business_operating_memory import FileBusinessOperatingMemoryStore; root,tenant,business,goal=sys.argv[1:]; store=FileBusinessOperatingMemoryStore(root_dir=Path(root)/'business_operating_memory'); store.remember_execution(tenant_id=tenant,business_id=business,run_id='synthetic-memory-fixture',goal=goal,completed=True,stop_reason='goal_reached',final_feedback={},step_count=1,profile={},constraints={},signals=[],meta={},channel='headless',region='eu',product_name='BusinesAIOS')`,ledgerRoot,owner.tenant_id,owner.business_id,memoryGoal],{cwd:path.resolve(".."),timeout:15000,stdio:["ignore","pipe","pipe"]}));
  if (!(await goal.isVisible())) {
    const nav = page.getByRole("link",{name:"ИИ",exact:true});
    if (await nav.isVisible()) await nav.click(); else await headings.click();
  }
  const memoryReads=[];
  const onMemoryRequest=r=>{
    if(r.method()==="POST"&&/\/business-memory\/(summary|recent-runs)$/.test(r.url()))memoryReads.push(r);
  };
  page.on("request",onMemoryRequest);
  const refresh = page.getByRole("button",{name:"Обновить факты"});
  await expect(refresh).toBeEnabled();
  const memoryResponse=page.waitForResponse(r=>r.url().endsWith("/business-memory/summary")&&r.request().method()==="POST");
  await refresh.click();
  const memoryResult=await memoryResponse;expect(memoryResult.status()).toBe(200);
  const memoryBody=await memoryResult.json();expect(memoryBody).toMatchObject({tenant_id:owner.tenant_id,business_id:owner.business_id,total_runs:1});
  await expect(page.getByText("Последние решения · 1",{exact:true})).toBeVisible();
  await page.getByText("Последние решения · 1",{exact:true}).click();
  await expect(page.getByText(memoryGoal,{exact:true})).toBeVisible();
  await expect(refresh).toBeEnabled();
  page.off("request",onMemoryRequest);
  expect(memoryReads.map(r=>new URL(r.url()).pathname)).toEqual(["/api/business-memory/summary"]);
  expect(memoryReads[0].postDataJSON()).toEqual({tenant_id:owner.tenant_id,business_id:owner.business_id,recent_runs_limit:5});
  const handoff = async mode=>{
    draftMode=mode;
    if (!(await goal.isVisible())) {
      const nav = page.getByRole("link",{name:"ИИ",exact:true});
      if (await nav.isVisible()) await nav.click(); else await headings.click();
    }
    await goal.click();
    const projected = page.waitForResponse(r=>r.url().endsWith("/business-workspace/decision-draft")&&r.request().method()==="POST");
    await page.getByRole("button",{name:"Передать как черновик в Центр действий"}).click();
    const response=await projected; expect(response.status()).toBe(200);
    const data=await response.json(); expect(data.execution_allowed).toBe(false);
    if (mode === "line") { expect(catalogRequests).toBe(1); releaseCatalog(); }
    await expect(actionCenter).toBeVisible(); return data;
  };
  const customerRead=page.waitForResponse(r=>r.request().method()==="GET"&&r.url().endsWith("/business-workspace/customers"));
  const line=await handoff("line").finally(releaseCatalog);
  expect((await customerRead).status()).toBe(200);
  await expect(page.getByText("Восстанавливаем кабинет и проверяем подключения…",{exact:true})).toHaveCount(0);
  // The actual authenticated catalog is authoritative for optional initial
  // reads, not failed HTTP status suppression. Both enabled and disabled
  // configurations preserve the remaining owner workspace requests.
  expect(optionalRequests.sort()).toEqual([...(optionalReads.sales_sources?["sales-sources"]:[]),...(optionalReads.communications?["communications"]:[])].sort());
  expect(line).toMatchObject({suggested_provider_key:"line_messaging",recipient:"U-exact-fixture"});
  await expect(actionCenter.getByLabel("Канал для действия")).toHaveValue("line_messaging");
  await expect(actionCenter.getByLabel("ID получателя",{exact:true})).toHaveValue("U-exact-fixture");
  expect(catalogRequests).toBe(1);
  const unknown=await handoff("unknown"); expect(unknown.requires_recipient).toBe(true);
  await expect(actionCenter.getByLabel("Канал для действия")).toHaveValue("");
  await expect(actionCenter.getByLabel("Получатель",{exact:true})).toHaveValue("");
  await expect(actionCenter.getByRole("button",{name:"Подготовить к отправке"})).toBeDisabled();
  const whatsapp=await handoff("whatsapp"); expect(whatsapp.recipient).toBe("79990000001");
  await expect(actionCenter.getByLabel("Канал для действия")).toHaveValue("whatsapp_cloud");
  const opt=actionCenter.getByLabel("Получатель дал согласие на сообщения");
  const window=actionCenter.getByLabel(/Диалог находится в допустимом/);
  await opt.check(); await window.check();
  await actionCenter.getByLabel("Номер WhatsApp").fill("79990000002");
  await expect(opt).not.toBeChecked(); await expect(window).not.toBeChecked();
  await actionCenter.getByRole("button",{name:"Подготовить к отправке"}).click();
  await expect(actionCenter.getByText(/Без этого plain-text отправка заблокирована/)).toBeVisible();
  const foreign=runPrefix+"-foreign"; persist(foreign,owner.business_id+"-foreign",target.line);
  const denied=await page.request.post("/api/business-workspace/decision-draft",{headers:{"X-API-Key":owner.owner_session.api_key},data:{run_id:foreign,decision_id:"decision-1",action_id:"action-1"}});
  expect(denied.status()).toBe(404);
  expect(writes).toBe(0);
});
