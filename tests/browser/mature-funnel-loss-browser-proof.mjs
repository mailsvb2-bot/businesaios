import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { pathToFileURL } from "node:url";
import { randomUUID } from "node:crypto";
import path from "node:path";

const { chromium } = await import(pathToFileURL(process.env.PW_MODULE));
const url = new URL(process.env.PROOF_UI);
assert.equal(url.protocol,"http:");assert.ok(["127.0.0.1","localhost"].includes(url.hostname));
const runtimeRoot=path.resolve(process.env.PROOF_RUNTIME), repo=path.resolve(process.env.PROOF_REPO);
assert.match(path.basename(runtimeRoot),/^businessaios-browser-e2e-/);
const python=process.env.PROOF_PYTHON||"python";
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,args:["--no-sandbox","--disable-dev-shm-usage"]});
try {
 for (const [name,channel,width,height,mobile] of [["desktop","telegram",1280,900,false],["mobile","line",390,844,true]]) {
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:"America/New_York"});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  const writes=[];
  await page.route("**/*",route=>new URL(route.request().url()).origin===url.origin?route.continue():route.abort());
  page.on("request",r=>{if(r.method()==="POST" && (r.url().endsWith("/api/actions/execute")||r.url().includes("/checkout")||r.url().includes("/acquisition-plan/launch")))writes.push(r.postDataJSON());});
  try {
   await page.goto(url.origin+"/");
   await page.getByLabel("Название бизнеса").fill("Mature funnel "+name);
   await page.getByLabel("Email владельца").fill("funnel-"+randomUUID().slice(0,8)+"@example.test");
   await page.getByLabel("Сфера").fill("services");await page.getByLabel("Город").fill("Test");
   await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Больше клиентов/}).click();
   await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Продолжить/}).click();
   await page.getByRole("button",{name:/Советник/}).click();
   const registration=page.waitForResponse(r=>r.url().includes("/api/public-site/cta/start")&&r.request().method()==="POST");
   await page.getByRole("button",{name:/Создать мой ClientPlatform/}).click();
   const created=await registration;assert.equal(created.status(),200);const owner=await created.json();
   const headers={"X-API-Key":owner.owner_session.api_key},base=url.origin+"/api/business-workspace/commercial";
   assert.equal((await page.request.get(base+"/funnel-metrics",{headers})).status(),403);
   const seed=execFileSync(python,["-m","tests.browser.seed_verified_cta_owner",runtimeRoot,owner.intake_id,owner.tenant_id,owner.business_id,owner.user_id,"mature-loss",channel],{cwd:repo,env:{...process.env,PYTHONPATH:repo},encoding:"utf8",timeout:60000});
   const leadIds=JSON.parse(seed.match(/MATURE_FUNNEL_SEED_OK\s+(\{[^\n]+\})/)?.[1]||"null");assert.ok(leadIds?.new&&leadIds?.qualified&&leadIds?.immature);
   const finance=page.getByRole("link",{name:"Финансы",exact:true});if(await finance.isVisible())await finance.click();
   const panel=page.getByRole("region",{name:"Заказы и платежи"});await panel.waitFor({state:"visible"});
   const refreshed=page.waitForResponse(r=>r.url().endsWith("/commercial/leads")&&r.request().method()==="GET");
   await panel.getByRole("button",{name:"Обновить",exact:true}).click();assert.equal((await refreshed).status(),200);
   const diagnose=async()=>{
    const response=page.waitForResponse(r=>r.url().endsWith("/commercial/funnel-metrics")&&r.request().method()==="GET");
    await panel.getByRole("button",{name:"Проверить показатели"}).click();const actual=await response;assert.equal(actual.status(),200);
    const report=(await actual.json()).mature_funnel_loss;assert.equal(report.scope.tenant_id,owner.tenant_id);assert.equal(report.scope.business_id,owner.business_id);
    const stages=Object.fromEntries(report.stages.map(r=>[r.stage_id,r]));
    assert.deepEqual([stages.lead_to_qualification.previous_stage_count,stages.lead_to_qualification.current_stage_count,stages.lead_to_qualification.observed_loss_rate],[2,1,.5]);
    assert.deepEqual(stages.lead_to_qualification.review_lead_ids,[leadIds.new]);assert.deepEqual(stages.qualification_to_order.review_lead_ids,[leadIds.qualified]);
    assert.deepEqual([stages.qualification_to_order.previous_stage_count,stages.qualification_to_order.current_stage_count,stages.qualification_to_order.observed_loss_rate],[1,0,1]);
    assert.equal(stages.order_to_payment.observed_loss_rate,null);assert.deepEqual([stages.payment_to_repeat.previous_stage_count,stages.payment_to_repeat.current_stage_count,stages.payment_to_repeat.observed_loss_rate],[0,0,null]);assert.equal(stages.impression_to_click.previous_stage_count,null);
    assert.equal(report.primary_review_stage,"lead_to_qualification");assert.equal(report.causality_proven,false);assert.equal(report.outreach_authorized,false);
    return report;
   };
   const first=await diagnose();
   const diagnostic=panel.getByRole("region",{name:"Диагностика переходов зрелых обращений"});await diagnostic.waitFor({state:"visible"});
   assert.match(await diagnostic.innerText(),/Приоритет разбора.*Обращение → квалификация/);
   await diagnostic.getByText("Обращение → квалификация: 1 из 2",{exact:true}).click();
   assert.match(await diagnostic.innerText(),/Доля без подтверждённого перехода: 50%/);
   const leadButton=diagnostic.getByRole("button",{name:"Разобрать обращение № "+leadIds.new.slice(-8)});
   const leadContext=page.waitForResponse(r=>r.url().endsWith("/commercial/leads/"+leadIds.new+"/context"));
   await leadButton.click();assert.equal((await leadContext).status(),200);assert.equal(writes.length,0);
   const work=panel.getByLabel("Работа с лидом");await work.waitFor({state:"visible"});
   await work.getByLabel(/Следующий контакт \(Europe\/Berlin\)/).fill("2030-01-20T10:00");
   await work.getByLabel("Что сделать").selectOption("clarify_need");
   const action=page.waitForResponse(r=>r.url().endsWith("/api/actions/execute")&&r.request().method()==="POST");
   const reload=page.waitForResponse(r=>r.url().endsWith("/commercial/leads")&&r.request().method()==="GET");
   await work.getByRole("button",{name:"Запланировать",exact:true}).click();const executed=await action;assert.equal(executed.status(),200);
   const receipt=await executed.json();assert.equal(receipt.status,"verified",receipt.reason);assert.equal(receipt.details.lead.lead_id,leadIds.new);
   assert.equal(receipt.details.lead.next_contact_action,"clarify_need");assert.equal(receipt.details.lead.next_contact_at_ms,Date.parse("2030-01-20T09:00:00Z"));
   assert.equal((await reload).status(),200);await work.waitFor({state:"hidden"});
   const leads=await page.request.get(base+"/leads",{headers});assert.equal(leads.status(),200);
   const persisted=(await leads.json()).leads.find(l=>l.lead_id===leadIds.new);assert.equal(persisted.next_contact_action,"clarify_need");
   const second=await diagnose();assert.deepEqual(second.stages,first.stages,"scheduling is not qualification or lost money");
   await diagnostic.waitFor({state:"visible"});
   await page.route("**/commercial/funnel-metrics",async route=>{const response=await route.fetch();const json=await response.json();json.mature_funnel_loss.scope.business_id="foreign";await route.fulfill({json});});
   await panel.getByRole("button",{name:"Проверить показатели"}).click();
   await panel.getByText(/Данные не подтверждены/).waitFor({state:"visible"});assert.equal(await diagnostic.count(),0);
   assert.equal(writes.length,1);assert.equal(writes[0].payload.op,"crm_next");
   assert.equal(JSON.parse(writes[0].payload.arg).lead_id,leadIds.new);
   const orders=await page.request.get(base+"/orders",{headers});assert.equal(orders.status(),200);assert.deepEqual((await orders.json()).orders,[]);
   console.log("MATURE_FUNNEL_BROWSER_OK",name,channel,"cohort=2 qualified=1 orders=0 immature_excluded early_repeat_unknown selected_lead_signed_next_action scope_tamper_blocked no_outreach");
  } finally {await context.close();}
 }
} finally {await browser.close();}
