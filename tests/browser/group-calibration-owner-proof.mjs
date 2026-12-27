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
let first;
for(const [name,engine,options] of [["desktop",chromium,{viewport:{width:1280,height:900}}],["mobile",webkit,devices["iPhone 13"]]]){
 const browser=await engine.launch({headless:true});
 try {
  const context=await browser.newContext(options);
  const page=await context.newPage();page.setDefaultTimeout(45000);
  const writes=[];
  await page.route("**/*",route=>new URL(route.request().url()).origin===url.origin?route.continue():route.abort());
  page.on("request",r=>{if(r.method()==="POST"&&(/actions\/execute|\/checkout|\/reconcile|qualification-experiments/.test(r.url())))writes.push(r.url());});
  await page.goto(url.origin+"/");
  const route=url.origin+"/api/business-workspace/commercial/funnel-metrics";
  {
   await page.getByLabel("Название бизнеса").fill("Synthetic calibration");
   await page.getByLabel("Email владельца").fill("calibration-"+randomUUID().slice(0,8)+"@example.test");
   await page.getByLabel("Сфера").fill("services");await page.getByLabel("Город").fill("Test");
   await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Больше клиентов/}).click();
   await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Продолжить/}).click();
   await page.getByRole("button",{name:/Советник/}).click();
   const registration=page.waitForResponse(r=>r.url().includes("/api/public-site/cta/start")&&r.request().method()==="POST");
   await page.getByRole("button",{name:/Создать мой ClientPlatform/}).click();
   const created=await registration;assert.equal(created.status(),200);var owner=await created.json();
   assert.equal((await page.request.get(route,{headers:{"X-API-Key":owner.owner_session.api_key}})).status(),403);
   const seed=execFileSync(process.env.PROOF_PYTHON,["-m","tests.browser.group_calibration_fixture","seed",root,owner.intake_id,owner.tenant_id,owner.business_id,owner.user_id],{cwd:repo,env:{...process.env,PYTHONPATH:repo},encoding:"utf8",timeout:100000});
   assert.match(seed,/SYNTHETIC_CALIBRATION_SEEDED/);
  }
  const finance=page.getByRole("link",{name:"Финансы",exact:true});
  if(await finance.isVisible())await finance.click();
  else if(await page.getByRole("button",{name:"Финансы",exact:true}).isVisible())await page.getByRole("button",{name:"Финансы",exact:true}).click();
  const panel=page.getByRole("region",{name:"Заказы и платежи"});await panel.waitFor({state:"visible"});
  const response=page.waitForResponse(r=>r.url()===route&&r.request().method()==="GET");
  await panel.getByRole("button",{name:"Проверить показатели"}).click();
  const result=await response;assert.equal(result.status(),200);
  const data=await result.json();assert.equal(data.mature_funnel_loss.scope.tenant_id,owner.tenant_id);assert.equal(data.mature_funnel_loss.scope.business_id,owner.business_id);
  const proof=data.buyer_qualification.calibration_readiness;assert.equal(proof.prospective_validation,false);assert.equal(proof.individual_prediction,false);
  assert.equal(proof.channels.length,1);const row=proof.channels[0];
  assert.equal(row.status,"ready_for_group_validation");assert.deepEqual([row.train_leads,row.train_captures,row.holdout_leads,row.holdout_captures],[100,12,80,10]);
  assert.equal(row.group_reference_rate,.12);assert.equal(row.holdout_rate,.125);
  if(name==="desktop")first=row;else assert.deepEqual(row,first);
  const section=panel.getByRole("region",{name:"Калибровочная проверка группового ориентира"});
  await section.waitFor({state:"visible"});
  const contents=await section.innerText();
  assert.match(contents,/12 из 100/);assert.match(contents,/10 из 80/);assert.match(contents,/Групповой ориентир для последующей проверки: 12%/);
  assert.match(contents,/Проспективная проверка ещё не выполнена/);assert.match(contents,/не вероятность покупки конкретного клиента/);assert.match(contents,/ошибка Брайера/);
  assert.equal(writes.length,0);assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
  console.log("GROUP_CALIBRATION_BROWSER_OK",name,"canonical scope, purged mature holdout, descriptive reference only, no action");
  await context.close();
 }finally{await browser.close();}
}
