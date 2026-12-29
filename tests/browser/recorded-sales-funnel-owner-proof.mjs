import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { pathToFileURL } from "node:url";
import { randomUUID } from "node:crypto";
import path from "node:path";

const { chromium, devices } = await import(pathToFileURL(process.env.PW_MODULE));
const url = new URL(process.env.PROOF_UI);
assert.equal(url.protocol,"http:");assert.equal(url.hostname,"127.0.0.1");
const runtimeRoot=path.resolve(process.env.PROOF_RUNTIME), repo=path.resolve(process.env.PROOF_REPO);
assert.match(path.basename(runtimeRoot),/^businessaios-browser-e2e-/);
const python=process.env.PROOF_PYTHON||"python";
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,args:["--no-sandbox","--disable-dev-shm-usage"]});
try {
 for(const [name,channel,options] of [["desktop","telegram",{viewport:{width:1280,height:900}}],["mobile","line",devices["Pixel 7"]]]) {
  const context=await browser.newContext({...options,timezoneId:"America/New_York"});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  await page.route("**/*",route=>new URL(route.request().url()).origin===url.origin?route.continue():route.abort());
  const writes=[];
  page.on("request",r=>{if(r.method()==="POST"&&(r.url().endsWith("/api/actions/execute")||r.url().includes("/checkout")))writes.push(r.url());});
  try {
   await page.goto(url.origin+"/");
   await page.getByLabel("Название бизнеса").fill("Recorded sales "+name);
   await page.getByLabel("Email владельца").fill("funnel-"+randomUUID().slice(0,8)+"@example.test");
   await page.getByLabel("Сфера").fill("services");await page.getByLabel("Город").fill("Test");
   await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Больше клиентов/}).click();
   await page.getByRole("button",{name:/Продолжить/}).click();await page.getByRole("button",{name:/Продолжить/}).click();
   await page.getByRole("button",{name:/Советник/}).click();
   const registration=page.waitForResponse(r=>r.url().includes("/api/public-site/cta/start")&&r.request().method()==="POST");
   await page.getByRole("button",{name:/Создать мой ClientPlatform/}).click();
   const created=await registration;assert.equal(created.status(),200);const owner=await created.json();
   const headers={"X-API-Key":owner.owner_session.api_key},base=url.origin+"/api/business-workspace/";
   const seed=execFileSync(python,["-m","tests.browser.seed_verified_cta_owner",runtimeRoot,owner.intake_id,owner.tenant_id,owner.business_id,owner.user_id,"observed-funnel",channel],
    {cwd:repo,env:{...process.env,PYTHONPATH:repo},encoding:"utf8",timeout:60000});
   const ids=JSON.parse(seed.match(/RECORDED_SALES_FUNNEL_SEED_OK\s+(\{[^\n]+\})/)?.[1]||"null");assert.ok(ids?.direct?.[0]);
   const actual=await page.request.get(base+"sales-sources",{headers});assert.equal(actual.status(),200);
   const body=await actual.json();assert.equal(body.business_id,owner.business_id);assert.equal(body.canonical_source,"channels");
   const f=body.sources.find(x=>x.key==="channels").funnel;
   assert.equal(f.basis,"observed_stages");assert.deepEqual([f.won,f.lost,f.reached.qualified,f.reached.checkout],[2,1,2,1]);
   assert.equal(f.loss_stages.engaged,1);assert.equal(f.loss_stages.qualified,0);
   const sales=page.getByRole("navigation",{name:"Разделы кабинета"}).getByRole("link",{name:"Продажи",exact:true});
   const salesButton=page.getByRole("button",{name:"Продажи",exact:true});
   if(await sales.isVisible())await sales.click();else if(await salesButton.isVisible())await salesButton.click();
   const funnel=page.getByLabel("Воронка продаж");await funnel.waitFor({state:"visible"});
   await funnel.getByText(/Выигранная сделка не подтверждает оплату/).waitFor({state:"visible"});
   const edge=funnel.locator(".timeline-row").filter({hasText:"Оплата → Купил"});
   assert.match(await edge.innerText(),/100% \(1 из 1\)/);
   const customers=page.getByRole("navigation",{name:"Разделы кабинета"}).getByRole("link",{name:"Клиенты",exact:true});
   const customersButton=page.getByRole("button",{name:"Клиенты",exact:true});
   if(await customers.isVisible())await customers.click();else if(await customersButton.isVisible())await customersButton.click();
   const read=await page.request.get(base+"customers?customer_id="+ids.direct[0],{headers});assert.equal(read.status(),200);
   const card=(await read.json()).sales.leads;assert.equal(card.length,1);assert.ok(!JSON.stringify(card).includes("Unbound other account"));assert.equal(card[0].recorded_result,"won");assert.equal(card[0].confirmed_result,null);
   await page.getByRole("button",{name:/Fixture direct/i}).click();
   await page.getByText("Отмечено в CRM: сделка выиграна; платёж не проверен",{exact:true}).waitFor({state:"visible"});
   assert.equal(await page.getByText("Подтверждённый результат: оплата получена",{exact:true}).count(),0);
   assert.equal(await page.getByText("Unbound other account",{exact:false}).count(),0);
   assert.deepEqual(writes,[]);
   console.log("RECORDED_SALES_FUNNEL_BROWSER_OK",name,channel);
  }finally{await context.close();}
 }
}finally{await browser.close();}
