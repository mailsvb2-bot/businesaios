import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const cfg=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const url="/business-workspace/acquisition/market-observations";
const counts=async()=>await fetch(origin.origin+"/__fixture__/counts").then(r=>r.json());
const get=async(scope=cfg.owner)=>{const r=await fetch(origin.origin+url,{headers:{"X-API-Key":scope.key}});assert.equal(r.status,200);return r.json();};
const mutate=async(name,body={})=>{const r=await fetch(origin.origin+"/__fixture__/"+name,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});assert.equal(r.status,200);return r.json();};
const signed=async(row,scope=cfg.owner)=>{const start=Date.now();const response=await fetch(origin.origin+"/actions/execute",{method:"POST",headers:{"Content-Type":"application/json","X-Action-ID":row.key,"X-Idempotency-Key":row.key,"X-API-Key":scope.key},body:JSON.stringify(row.body)});console.log("SIGNED_ACTION_HTTP",response.status,Date.now()-start);return response;};
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 const page=await browser.newPage({viewport:{width:process.env.PROOF_DESKTOP==="1"?1440:390,height:900}});
 // Fixture observation deadline, not a production latency claim. Keep actual HTTP durations.
 page.setDefaultTimeout(60000);
 const starts=new Map();
 page.on("pageerror",error=>console.error("PAGE_ERROR",error.message));
 page.on("console",message=>{if(message.type()==="error")console.error("PAGE_CONSOLE",message.text());});
 page.on("response",response=>{if(new URL(response.url()).origin===origin.origin&&response.status()>=400)console.error("PAGE_HTTP",new URL(response.url()).pathname,response.status());if(new URL(response.url()).pathname==="/actions/execute"&&starts.has(response.request()))console.log("BROWSER_ACTION_HTTP",response.status(),Date.now()-starts.get(response.request()));});
 await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
 const navigation=await page.goto(origin.origin+"/__fixture__/market");assert.equal(navigation.status(),200);
 await page.getByText("Первый владелец",{exact:true}).waitFor();
 const area=page.getByRole("region",{name:"Наблюдения открытого рынка"});
 const refresh=area.getByRole("button",{name:"Показать наблюдения"});
 const select=area.getByLabel("Выберите приоритетную тему исследования");
 const save=area.getByRole("button",{name:"Сохранить гипотезу через DecisionCore",exact:true});
 const saved=area.getByText("Гипотеза сохранена и обнаружена в каноническом backlog.");
 const alert=area.getByRole("alert");
 // Read actual option labels rather than assuming order; selected canonical IDs are asserted in every POST.
 const choose=async row=>{const source=row.action_hints.market_source_url;const options=await select.locator("option").allTextContents();const label=options.find(x=>x.startsWith(source+" — "));assert.ok(label,source);await select.selectOption({label});await save.waitFor();};
 const read=await get(), a=read.opportunities.find(r=>r.action_hints.market_opportunity_id===cfg.selection.market_opportunity_id), b=read.opportunities.find(r=>r!==a);
 assert.equal(read.opportunities.length,2);assert.ok(a&&b);assert.equal((await counts()).plans,0);
 await refresh.click();await select.waitFor();await choose(a);
 const attempts=[];let mode="lost-request",heldResolve,releaseHeld;
 await page.route("**/actions/execute",async route=>{
   const req=route.request(), row={key:req.headers()["x-idempotency-key"],action:req.headers()["x-action-id"],body:req.postDataJSON()};
   starts.set(req,Date.now());assert.equal(row.key,row.action);assert.match(row.key,/^market-funnel-[a-f0-9]{64}$/);attempts.push(row);
   if(mode==="lost-request"){mode="live";return route.abort("failed");}
   if(mode==="lost-ack-denominator"){
      mode="live";const committed=await signed(row);assert.equal(committed.status,200);assert.equal((await committed.json()).status,"verified");
      await mutate("denominator");return route.abort("failed");
   }
   if(mode==="held-ack"){
      mode="live";const response=await signed(row);assert.equal(response.status,200);const json=await response.json();assert.equal(json.status,"verified");
      heldResolve();await releaseHeld;return route.fulfill({json}).catch(()=>{});
   }
   return route.continue();
 });
 await save.click();await alert.filter({hasText:"Повтор использует тот же запрос и ключ"}).waitFor();
 assert.equal(attempts.length,1);assert.equal((await counts()).plans,0);
 await save.click();await saved.waitFor();assert.deepEqual(attempts[0],attempts[1]);
 assert.equal((await counts()).plans,1);assert.equal(attempts[0].body.payload.goal.market_opportunity_id,a.action_hints.market_opportunity_id);
 // Commit the second selected hypothesis, lose ACK and mutate only the measured CRM denominator.
 await choose(b);mode="lost-ack-denominator";await save.click();await alert.filter({hasText:"данные изменились или недоступны"}).waitFor();
 assert.equal(await select.inputValue(),"");assert.equal(await save.count(),0);assert.equal(attempts.length,3);assert.equal((await counts()).plans,2);
 const refreshed=await get(), changed=refreshed.opportunities.find(r=>r.action_hints.market_opportunity_id===b.action_hints.market_opportunity_id);
 assert.equal(changed.action_hints.market_review_revision,b.action_hints.market_review_revision);assert.equal(changed.action_hints.lead_count,b.action_hints.lead_count+1);
 assert.notEqual(changed.action_hints.review_key,b.action_hints.review_key);
 let stale=await signed(attempts[2]);assert.equal(stale.status,409);assert.equal((await counts()).plans,2);
 // Only explicit new selection can begin a new, differently keyed hypothesis.
 await choose(changed);await alert.filter({hasText:"Выбраны новые данные"}).waitFor();await save.click();await saved.waitFor();
 assert.equal(attempts.length,4);assert.notEqual(attempts[2].key,attempts[3].key);assert.equal(attempts[3].body.payload.goal.market_opportunity_id,b.action_hints.market_opportunity_id);assert.equal((await counts()).plans,3);
 // Refresh changes a canonical review revision (archive); old selection is cleared without executing.
 const archived=await mutate("archive",{opportunity_id:b.action_hints.market_opportunity_id,revision:changed.action_hints.market_review_revision});assert.notEqual(archived.revision,changed.action_hints.market_review_revision);
 await refresh.click();await select.waitFor();assert.equal(await select.inputValue(),"");assert.equal(attempts.length,4);assert.equal((await counts()).plans,3);
 // A response from a previous owner must not rehydrate a new actor/business view.
 const next=(await get()).opportunities.find(r=>r.action_hints.market_opportunity_id===a.action_hints.market_opportunity_id);assert.equal(next.saved_hypothesis_ids.length,0);
 await choose(next);let resolveHeld;const entered=new Promise(r=>heldResolve=r);releaseHeld=new Promise(r=>resolveHeld=r);mode="held-ack";
 await save.click();let holdTimeout;try{await Promise.race([entered,new Promise((_,reject)=>{holdTimeout=setTimeout(()=>reject(Error("held ACK did not commit within 60s")),60000);})]);}finally{clearTimeout(holdTimeout);}await page.getByRole("button",{name:"Другой владелец",exact:true}).click();
 await refresh.waitFor();resolveHeld();await page.getByLabel("Текущая сессия").getByText("actor").waitFor();
 assert.equal(await select.count(),0);assert.equal(await saved.count(),0);assert.equal(attempts.length,5);
 await refresh.click();await area.getByText(/Выберите подтверждённую приоритетную тему/).waitFor();assert.equal(await saved.count(),0);
 await page.getByRole("button",{name:"Другой бизнес",exact:true}).click();await refresh.click();await area.getByText("Для этого бизнеса ещё нет подтверждённых наблюдений.").waitFor();
 assert.equal(await select.count(),0);assert.equal(await save.count(),0);assert.equal(await saved.count(),0);assert.equal(attempts.length,5);
 assert.deepEqual(await counts(),{plans:4,foreign_plans:0,provider_calls:2});
 assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1),"no horizontal overflow");
 console.log("MARKET_HYPOTHESIS_SIGNED_BROWSER_OK",process.env.PROOF_DESKTOP==="1"?"desktop":"mobile",process.env.PROOF_PROVIDER,JSON.stringify(await counts()));
} finally {await browser.close();}
