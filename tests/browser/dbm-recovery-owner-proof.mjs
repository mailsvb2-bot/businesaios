import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const cfg=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const path="/business-workspace/";
const signed=async(relative,body,key,owner=cfg.owner)=>{
 const r=await fetch(origin.origin+path+relative,{method:body===undefined?"GET":"POST",headers:{"X-API-Key":owner.key,...(body===undefined?{}:{"X-Idempotency-Key":key,"Content-Type":"application/json"})},body:body===undefined?undefined:JSON.stringify(body)});
 assert.equal(r.status,200);return r.json();
};
const now=Date.now();
for(const process of ["fixture_a","fixture_b"]){
 for(const [index,days] of [8,6,4,2,0].entries()){
  const body={process_key:process,occurred_at:new Date(now-days*86400000-1000).toISOString(),manual_minutes:45,actor_cost_per_hour_minor:50000,direct_loss_minor:1000,revenue_at_risk_minor:0,currency:"RUB",automation_fit:.9,operational_risk:.1};
  const row=await signed("process-observations",body,process+"-"+index);assert.equal(row.process_key,process);assert.equal(row.business_id,cfg.owner.business_id);
 }
}
const discovery=await signed("process-opportunities");assert.equal(discovery.opportunities.length,2);
const counts=async()=>await fetch(origin.origin+"/__fixture__/counts").then(r=>r.json());
const initialCounts=await counts();
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 const page=await browser.newPage({viewport:{width:process.env.PROOF_DESKTOP==="1"?1440:390,height:900}});
 page.setDefaultTimeout(20000);
 await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
 await page.goto(origin.origin);
 const a=page.getByRole("button",{name:/fixture_a.*Приоритет/}),b=page.getByRole("button",{name:/fixture_b.*Приоритет/});
 await page.getByRole("button",{name:"Найти потери",exact:true}).click();
 await a.waitFor();await b.waitFor();await a.click();
 let requests=[],built,decided,dropBuild=true,dropDecision=true;
 let releaseHeld,heldCommitResolve;
 await page.route("**/process-opportunities/*/blueprint",async route=>{
  const req=route.request(),relative=new URL(req.url()).pathname.slice(path.length),key=req.headers()["x-idempotency-key"],body=req.postDataJSON();
  requests.push({kind:"build",relative,key,body});
  if(dropBuild){dropBuild=false;built=await signed(relative,body,key);return route.abort("failed");}
  if(releaseHeld) {const hold=releaseHeld;const actual=await signed(relative,body,key);heldCommitResolve();await hold;return route.fulfill({json:actual}).catch(()=>{});}
  return route.continue();
 });
 await page.getByRole("button",{name:"Подготовить безопасный план",exact:true}).click();
 await page.getByRole("alert").waitFor();
 assert.equal(await b.isDisabled(),true);
 await page.getByRole("button",{name:"Повторить исходный запрос",exact:true}).click();
 await page.getByRole("button",{name:"Передать цель в DecisionCore",exact:true}).waitFor();
 assert.deepEqual(requests[0],requests[1]);assert.equal(built.blueprint.process_key,"fixture_a");
 await page.route("**/process-blueprints/*/decision",async route=>{
  const req=route.request(),relative=new URL(req.url()).pathname.slice(path.length),key=req.headers()["x-idempotency-key"],body=req.postDataJSON();
  requests.push({kind:"decision",relative,key,body});
  if(dropDecision){dropDecision=false;decided=await signed(relative,body,key);return route.abort("failed");}
  const replay=await signed(relative,body,key);assert.equal(replay.run_id,decided.run_id);
  return route.fulfill({json:replay});
 });
 await page.getByRole("button",{name:"Передать цель в DecisionCore",exact:true}).click();
 await page.getByRole("alert").waitFor();await page.getByRole("button",{name:"Повторить исходный запрос",exact:true}).click();
 await page.getByText("Цель передана существующему DecisionCore. Это ещё не доказательство исполнения вмешательства.",{exact:true}).waitFor();
 assert.deepEqual(requests[2],requests[3]);assert.equal(await page.getByRole("button",{name:"Передать цель в DecisionCore",exact:true}).isDisabled(),true);
 await page.getByRole("button",{name:"Проверить результат",exact:true}).click();
 await page.getByText(/Измерение ещё не открыто/).waitFor();
 assert.equal(await page.locator(".dbm-measure-card").count(),0);
 // Test-only malformed readback and failed read: never present a foreign or causal ROI.
 const routePattern="**/process-blueprints/*/measurement";
 await page.route(routePattern,route=>route.fulfill({json:{tenant_id:cfg.owner.tenant_id,business_id:cfg.owner.business_id,blueprint_id:"foreign-blueprint",status:"ok",measurement_ready:true,measurement:{causal_claim_allowed:true}}}));
 await page.getByRole("button",{name:"Проверить результат",exact:true}).click();await page.getByRole("alert").waitFor();
 assert.equal(await page.locator(".dbm-measure-card").count(),0);
 await page.unroute(routePattern);
 // Synthetic UI-only positive ROI projection (not a real intervention): a failed read must erase it.
 const period={observations:5,manual_minutes_per_30d:300,realized_loss_per_30d:null,confidence:.7};
 const synthetic={tenant_id:cfg.owner.tenant_id,business_id:cfg.owner.business_id,blueprint_id:built.blueprint.blueprint_id,status:"ok",measurement_ready:true,
  measurement:{blueprint_id:built.blueprint.blueprint_id,process_key:"fixture_a",intervention_id:"synthetic-ui-fixture",causal_claim_allowed:false,
    evidence_grade:"measured",comparison_design:"before_after",manual_minutes_saved_per_30d:100,manual_time_improvement_ratio:.2,gross_savings_per_30d:null,intervention_cost_per_30d:null,net_benefit_per_30d:null,roi_ratio:null,
    baseline:period,after:period,comparison_period:{baseline_start:"2026-01-01",baseline_end:"2026-01-30",after_start:"2026-02-01",after_end:"2026-02-28"},
    measured_effect:{manual_minutes_saved_per_30d:100,net_benefit_per_30d:null},confidence:{score:.7,evidence_grade:"measured",comparison_design:"before_after"},copy:{causal_note:"Synthetic UI fixture only"}}};
 await page.route(routePattern,route=>route.fulfill({json:synthetic}));
 await page.getByRole("button",{name:"Проверить результат",exact:true}).click();
 await page.locator(".dbm-measure-card").waitFor();
 await page.unroute(routePattern);await page.route(routePattern,route=>route.fulfill({status:503,json:{detail:"synthetic_read_failure"}}));
 await page.getByRole("button",{name:"Проверить результат",exact:true}).click();await page.getByRole("alert").waitFor();
 assert.equal(await page.locator(".dbm-measure-card").count(),0);
 await page.unroute(routePattern);
 // Rebuilding the same plan in this tab restores the confirmed projection, no new decision request.
 await page.getByRole("button",{name:"Подготовить безопасный план",exact:true}).click();
 await page.getByText("Для этого плана уже подтверждён результат DecisionCore.",{exact:true}).waitFor();
 assert.equal(await page.getByRole("button",{name:"Передать цель в DecisionCore",exact:true}).isDisabled(),true);
 assert.equal(requests.filter(x=>x.kind==="decision").length,2);
 const confirmedCounts=await counts();
 assert.equal(confirmedCounts.blueprints,initialCounts.blueprints+1);
 assert.equal(confirmedCounts.bindings,initialCounts.bindings+1);
 assert.deepEqual(confirmedCounts.calls,initialCounts.calls);
 // A new actual observation invalidates the plan and all downstream results.
 await page.locator("details.dbm-evidence-entry summary").click();
 await page.getByLabel("Процесс",{exact:true}).fill("fixture_b");
 await page.getByLabel("Когда произошло",{exact:true}).fill(new Date(Date.now()-3600000).toISOString().slice(0,16));
 await page.getByLabel("Ручное время, мин",{exact:true}).fill("45");
 await page.getByRole("button",{name:"Сохранить факт",exact:true}).click();
 await page.getByText(/Факт сохранён как owner-asserted evidence/).waitFor();
 await b.waitFor();assert.equal(await page.locator(".dbm-build-card").count(),0);
 // Actual signed old-owner build response is held while account changes.
 await b.click();
 let release;releaseHeld=new Promise(r=>{release=r;});
 const committed=new Promise(r=>{heldCommitResolve=r;});
 await page.getByRole("button",{name:"Подготовить безопасный план",exact:true}).click();await committed;
 await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
 release();releaseHeld=null;
 await page.getByRole("button",{name:"Найти потери",exact:true}).click();
 await page.getByText(/Пока недостаточно серверных процессных фактов/).waitFor();
 assert.equal(await page.locator(".dbm-build-card").count(),0);
 assert.equal(await page.locator(".dbm-measure-card").count(),0);
 console.log("DBM_SIGNED_RECOVERY_OK",process.env.PROOF_DESKTOP==="1"?"desktop":"mobile");
}finally{await browser.close();}
