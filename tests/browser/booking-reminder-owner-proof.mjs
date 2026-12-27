import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {pathToFileURL} from "node:url";
import {randomUUID} from "node:crypto";
import path from "node:path";

const {chromium,webkit,devices}=await import(pathToFileURL(process.env.PW_MODULE));
const url=new URL(process.env.PROOF_UI);
assert.equal(url.protocol,"http:");assert.equal(url.hostname,"127.0.0.1");
const root=path.resolve(process.env.PROOF_RUNTIME),repo=path.resolve(process.env.PROOF_REPO);
assert.match(path.basename(root),/^businessaios-browser-e2e-/);
for(const [name,channel,engine,options] of [["desktop","vk",chromium,{viewport:{width:1280,height:900}}],["mobile","max",webkit,devices["iPhone 13"]]]){
 const browser=await engine.launch({headless:true});
 try {
  const context=await browser.newContext(options);
  const page=await context.newPage();page.setDefaultTimeout(45000);
  await page.route("**/*",route=>new URL(route.request().url()).origin===url.origin?route.continue():route.abort());
  await page.goto(url.origin+"/");
  const route=url.origin+"/api/business-workspace/commercial/services";
  await page.getByLabel("Название бизнеса").fill("Synthetic reminder "+name);
  await page.getByLabel("Email владельца").fill("reminder-"+randomUUID().slice(0,8)+"@example.test");
  await page.getByLabel("Сфера").fill("services");await page.getByLabel("Город").fill("Test");
  await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Больше клиентов/}).click();
  await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Продолжить/}).click();
  await page.getByRole("button",{name:/Советник/}).click();
  const registration=page.waitForResponse(r=>r.url().includes("/api/public-site/cta/start")&&r.request().method()==="POST");
  await page.getByRole("button",{name:/Создать мой ClientPlatform/}).click();
  const created=await registration;assert.equal(created.status(),200);const owner=await created.json();
  assert.equal((await page.request.get(route,{headers:{"X-API-Key":owner.owner_session.api_key}})).status(),403);
  const seed=execFileSync(process.env.PROOF_PYTHON,["-m","tests.browser.seed_booking_reminder_review",root,owner.intake_id,owner.tenant_id,owner.business_id,owner.user_id,channel],{cwd:repo,env:{...process.env,PYTHONPATH:repo},encoding:"utf8",timeout:60000});
  const proof=JSON.parse(seed.match(/BOOKING_REMINDER_FIXTURE_OK\s+(\{[^\n]+\})/)?.[1]||"null");assert.ok(proof?.slot_id);
  const sales=page.getByRole("link",{name:"Продажи",exact:true});
  if(await sales.isVisible())await sales.click();
  else if(await page.getByRole("button",{name:"Продажи",exact:true}).isVisible())await page.getByRole("button",{name:"Продажи",exact:true}).click();
  const panel=page.getByRole("region",{name:"Предложения и записи"});await panel.waitFor({state:"visible"});
  const writes=[];page.on("request",r=>{if(r.method()==="POST")writes.push(r.url());});
  const response=page.waitForResponse(r=>r.url()===route&&r.request().method()==="GET");
  await panel.getByRole("button",{name:"Обновить предложения и записи"}).click();
  const actual=await response;assert.equal(actual.status(),200);
  const report=await actual.json();
  assert.equal(report.tenant_id,owner.tenant_id);assert.equal(report.business_id,owner.business_id);
  const confirmed=report.reminder_review.find(r=>r.slot_id===proof.slot_id);
  assert.equal(confirmed.revision,proof.revision);assert.equal(confirmed.channel,channel);
  assert.deepEqual(confirmed.offsets.map(o=>o.status),["delivery_verified","provider_accepted","future"]);
  const unknown=report.reminder_review.find(r=>r.slot_id==="unknown-slot");
  assert.deepEqual(unknown.offsets.map(o=>o.status),["unconfirmed","unconfirmed","future"]);
  assert.ok(!JSON.stringify(report.reminder_review).includes("synthetic-receipt")&&!JSON.stringify(report.reminder_review).includes("customer_id"));
  const section=panel.getByRole("region",{name:"Напоминания по записям"});
  await section.waitFor({state:"visible"});
  await section.getByText("Confirmed service · "+channel,{exact:true}).click();
  assert.match(await section.innerText(),/Доставка подтверждена/);
  assert.match(await section.innerText(),/Принято провайдером, доставка не подтверждена/);
  await section.getByText("Unknown service · "+channel,{exact:true}).click();
  assert.match(await section.innerText(),/Нет подтверждения/);
  assert.equal(writes.length,0);assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
  console.log("BOOKING_REMINDER_OWNER_WEB_OK",name,channel,"receipt truth, current revision, no outbound action");
  await context.close();
 }finally{await browser.close();}
}
