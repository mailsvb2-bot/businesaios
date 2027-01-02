import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
assert.match(process.env.PROOF_TLS_PIN,/^[A-Za-z0-9+/]{43}=$/);
const cfg=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const path="/business-workspace/";
const signed=async(relative,body,key)=>{
 const r=await fetch(origin.origin+path+relative,{method:body===undefined?"GET":"POST",headers:{"X-API-Key":cfg.owner.key,...(body===undefined?{}:{"X-Idempotency-Key":key,"Content-Type":"application/json"})},body:body===undefined?undefined:JSON.stringify(body)});
 assert.equal(r.status,200);return r.json();
};
for(const [i,d] of [8,6,4,2,0].entries()) await signed("process-observations",{process_key:"fixture_resume",occurred_at:new Date(Date.now()-d*86400000-1000).toISOString(),manual_minutes:45,actor_cost_per_hour_minor:50000,direct_loss_minor:1000,revenue_at_risk_minor:0,currency:"RUB",automation_fit:.9,operational_risk:.1},"fixture-resume-"+i);
const counts=async()=>await fetch(origin.origin+"/__fixture__/counts").then(r=>r.json());
const initial=await counts();
const width=Number(process.env.PROOF_WIDTH||1440);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+process.env.PROOF_TLS_PIN]});
try{
 const page=await browser.newPage({viewport:{width,height:900}});page.setDefaultTimeout(20000);
 await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
 const discover=async()=>{await page.getByRole("button",{name:"Найти потери",exact:true}).click();await page.getByRole("button",{name:/fixture_resume.*Приоритет/}).waitFor();};
 const build=async()=>{const response=page.waitForResponse(r=>r.url().endsWith("/blueprint")&&r.status()===200);await page.getByRole("button",{name:"Подготовить безопасный план",exact:true}).click();return (await (await response).json()).blueprint;};
 const decision=page.getByRole("button",{name:"Передать цель в DecisionCore",exact:true});
 const measure=page.getByRole("button",{name:"Проверить результат",exact:true});
 const reopen=bp=>page.getByRole("button",{name:"Открыть сохранённый план № "+bp.blueprint_id.slice(-8),exact:true});
 const measurePlan=async bp=>{const response=page.waitForResponse(r=>r.url().endsWith(`/process-blueprints/${bp.blueprint_id}/measurement`)&&r.status()===200);await measure.click();assert.equal((await (await response).json()).status,"intervention_not_verified");await page.getByText(/Измерение ещё не открыто/).waitFor();};
 await page.goto(origin.origin);await discover();const bp=await build();
 await decision.click();await page.getByText(/Цель передана существующему DecisionCore/).waitFor();await measurePlan(bp);
 await page.locator("details.dbm-evidence-entry summary").click();await page.getByLabel("Процесс",{exact:true}).fill("fixture_resume");await page.getByLabel("Когда произошло",{exact:true}).fill(new Date(Date.now()-60000).toISOString().slice(0,16));await page.getByLabel("Ручное время, мин",{exact:true}).fill("10");await page.getByRole("button",{name:"Сохранить факт",exact:true}).click();await page.getByText(/Факт сохранён как owner-asserted evidence/).waitFor();
 await page.getByRole("button",{name:/fixture_resume.*Приоритет/}).waitFor();assert.equal(await measure.count(),0);
 await reopen(bp).click();assert.equal(await decision.isDisabled(),true);await measurePlan(bp);
 await page.reload();await discover();await reopen(bp).click();assert.equal(await decision.isDisabled(),true);await measurePlan(bp);
 await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();await page.getByRole("button",{name:"Найти потери",exact:true}).click();await page.getByText(/Пока недостаточно серверных процессных фактов/).waitFor();assert.equal(await reopen(bp).count(),0);assert.equal(await measure.count(),0);
 await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();await discover();await reopen(bp).waitFor();
 const newer=await build();assert.notEqual(newer.blueprint_id,bp.blueprint_id);
 await page.reload();await discover();await reopen(newer).click();assert.equal(await decision.isEnabled(),true);assert.equal(await measure.isDisabled(),true);
 await reopen(bp).click();assert.equal(await decision.isDisabled(),true);await measurePlan(bp);
 const c=await counts();assert.equal(c.blueprints,initial.blueprints+2);assert.equal(c.bindings,initial.bindings+1);assert.deepEqual(c.calls,initial.calls);
 console.log("DBM_PERSISTED_PLAN_REOPEN_OK",width,bp.blueprint_id,"new observation/reload/owner switch/exact signed measurement/unsubmitted plan/no duplicate writes or external calls");
}finally{await browser.close()}
