import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const cfg=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());assert.ok(cfg.foreign_evidence_id);
const url="/business-workspace/acquisition/market-observations";
const counts=async()=>await fetch(origin.origin+"/__fixture__/counts").then(r=>r.json());
const get=async(scope=cfg.owner)=>{const r=await fetch(origin.origin+url,{headers:{"X-API-Key":scope.key}});assert.equal(r.status,200);return r.json();};
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 const mobile=process.env.PROOF_DESKTOP!=="1";
 const page=await browser.newPage({viewport:{width:mobile?390:1440,height:900},isMobile:mobile,hasTouch:mobile});
 page.setDefaultTimeout(60000);
 page.on("pageerror",error=>console.error("PAGE_ERROR",error.message));
 let writes=0,unexpected=0;
 await page.route("**/*",async route=>{
  const req=route.request(),u=new URL(req.url());
  if(u.origin!==origin.origin)return route.abort();
  if(req.method()==="POST"&&u.pathname==="/actions/execute"){
   writes++;const m=req.postDataJSON();
   assert.equal(m.action_type,"growth_strategy_generate@v1");
   assert.equal(m.payload.goal.market_evidence_id,cfg.selection.market_evidence_id);
   assert.equal(m.payload.goal.market_opportunity_id,cfg.selection.market_opportunity_id);
   assert.equal(m.payload.goal.market_review_revision,cfg.selection.market_review_revision);
   const response=await route.fetch();assert.equal(response.status(),200);
   assert.equal((await response.json()).status,"verified");return route.abort(); // commit acknowledged only by signed GET
  }
  if(req.method()!=="GET"){unexpected++;return route.abort();}
  return route.continue();
 });
 const view=await get(),ids=new Set(view.observations.map(r=>r.evidence_id));
 assert.equal(ids.size,32);assert.ok(view.history_limited);assert.ok(!ids.has(cfg.foreign_evidence_id));
 assert.equal(view.opportunities.length,2);
 assert.ok(view.opportunities.every(r=>ids.has(r.action_hints.market_evidence_id)));
 const a=view.opportunities.find(r=>r.action_hints.market_opportunity_id===cfg.selection.market_opportunity_id);assert.ok(a);
 await page.goto(origin.origin+"/__fixture__/market");
 const area=page.getByRole("region",{name:"Наблюдения открытого рынка"});
 const show=area.getByRole("button",{name:"Показать наблюдения"});
 const select=area.getByLabel("Выберите приоритетную тему исследования");
 await show.click();await select.waitFor();await expect(select.locator("option")).toHaveCount(3);
 const label=(await select.locator("option").allTextContents()).find(t=>t.startsWith(a.action_hints.market_source_url+" — "));assert.ok(label);
 await select.selectOption({label});
 await expect(area.getByText("Выбранный источник: "+a.action_hints.market_source_url,{exact:true})).toBeVisible();
 assert.equal((await counts()).plans,0);
 await area.getByRole("button",{name:"Сохранить гипотезу через DecisionCore",exact:true}).click();
 await area.getByText("Гипотеза сохранена и обнаружена в каноническом backlog.").waitFor();
 const saved=(await get()).opportunities.find(r=>r.action_hints.market_opportunity_id===cfg.selection.market_opportunity_id);
 assert.equal(saved.saved_hypothesis_ids.length,1);assert.equal(writes,1);
 await page.reload();await show.click();await select.selectOption({label});
 await area.getByText("Гипотеза сохранена и обнаружена в каноническом backlog.").waitFor();
 await page.getByRole("button",{name:"Другой бизнес",exact:true}).click();await show.click();
 await area.getByText("Для этого бизнеса ещё нет подтверждённых наблюдений.").waitFor();
 assert.equal(await select.count(),0);assert.equal((await get(cfg.foreign)).observations.length,0);
 assert.equal(writes,1);assert.equal(unexpected,0);
 assert.deepEqual(await counts(),{plans:1,foreign_plans:0,provider_calls:2});
 console.log("MARKET_PRIORITY_WINDOW_SIGNED_BROWSER_OK",mobile?"mobile":"desktop",process.env.PROOF_PROVIDER,"101 newer observations, exact prior priority, one verified hypothesis, reload, foreign business deny");
}finally{await browser.close();}
