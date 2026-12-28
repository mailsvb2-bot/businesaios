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
   const seed=execFileSync(python,["-m","tests.browser.seed_verified_cta_owner",runtimeRoot,owner.intake_id,owner.tenant_id,owner.business_id,owner.user_id,"mature-growth",channel],{cwd:repo,env:{...process.env,PYTHONPATH:repo},encoding:"utf8",timeout:60000});
   const leadIds=JSON.parse(seed.match(/MATURE_FUNNEL_SEED_OK\s+(\{[^\n]+\})/)?.[1]||"null");assert.equal(Object.keys(leadIds).length,30);
   const finance=page.getByRole("link",{name:"Финансы",exact:true});if(await finance.isVisible())await finance.click();
   const panel=page.getByRole("region",{name:"Заказы и платежи"});await panel.waitFor({state:"visible"});
   const refreshed=page.waitForResponse(r=>r.url().endsWith("/commercial/leads")&&r.request().method()==="GET");
   await panel.getByRole("button",{name:"Обновить",exact:true}).click();assert.equal((await refreshed).status(),200);
   const observed=page.waitForResponse(r=>r.url().endsWith("/commercial/funnel-metrics")&&r.request().method()==="GET");
   await panel.getByRole("button",{name:"Проверить показатели"}).click();
   const report=await (await observed).json(), advice=report.mature_qualification_advisory;
   assert.equal(advice.hypothesis.action_hints.lead_count,30);assert.equal(advice.hypothesis.action_hints.qualified_count,4);
   assert.deepEqual(advice.saved_hypothesis_ids,[]);
   const section=panel.getByRole("article",{name:"Гипотеза квалификации по зрелым обращениям"});
   await section.waitFor({state:"visible"});assert.match(await section.innerText(),/Бюджет 0/);assert.equal(writes.length,0);
   await section.getByRole("button",{name:"Подготовить сохранение гипотезы"}).click();assert.equal(writes.length,0);
   let ack=null;
   await page.route("**/api/actions/execute",async route=>{const response=await route.fetch();ack=await response.json();assert.equal(response.status(),200);assert.equal(ack.status,"verified",ack.reason);await route.abort();});
   await section.getByRole("button",{name:"Подтвердить сохранение гипотезы"}).click();
   await panel.getByText("Гипотеза сохранена и подтверждена сервером. Эксперимент не запущен.",{exact:true}).waitFor({state:"visible"});
   await section.getByText("Сохранено в плане роста.",{exact:true}).waitFor({state:"visible"});
   assert.equal(writes.length,1);assert.equal(writes[0].action_type,"growth_strategy_generate@v1");assert.deepEqual(writes[0].payload.goal,advice.goal);assert.equal(ack.status,"verified");
   const reread=await page.request.get(base+"/funnel-metrics",{headers});assert.equal(reread.status(),200);
   const saved=(await reread.json()).mature_qualification_advisory;assert.equal(saved.action_id,advice.action_id);assert.equal(saved.saved_hypothesis_ids.length,1);
   const orders=await page.request.get(base+"/orders",{headers});assert.equal(orders.status(),200);assert.deepEqual((await orders.json()).orders,[]);
   console.log("MATURE_GROWTH_BROWSER_OK",name,channel,"cohort=30 qualified=4 confirmed_twice signed_write_ack_lost canonical_readback no_duplicate no_external_effect");
  } finally {await context.close();}
 }
} finally {await browser.close();}
