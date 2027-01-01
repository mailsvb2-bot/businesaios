import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium}=await import(pathToFileURL(process.env.PW_MODULE));
const target=new URL(process.env.PROOF_UI);assert.equal(target.protocol,"https:");assert.equal(target.hostname,"127.0.0.1");assert.match(process.env.PROOF_TLS_PIN,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+process.env.PROOF_TLS_PIN]});
const context=await browser.newContext({viewport:{width:process.env.PROOF_DESKTOP==="1"?1440:390,height:900}});
try {
 const page=await context.newPage(), origin=process.env.PROOF_UI;
 const endpoint="/business-workspace/discovery/assertions";
 const reads="/business-workspace/discovery";
 const counts=async()=>await page.evaluate(()=>fetch("/__fixture__/counts").then(r=>r.json()));
 const before=await fetch(origin+"/__fixture__/scope").then(r=>r.json());
 const seed={"identity.display_name":"Synthetic shop","identity.website":"https://example.invalid","identity.industry":"retail","identity.business_model":"goods","market.city":"Synthetic city","market.region":"Synthetic region","offer.summary":"Training fixture","economics.average_check":{amount_minor:12500,currency:"RUB"},"economics.margin_pct":null,"sales.has_clients":"yes","acquisition.test_budget_7d":{amount_minor:50000,currency:"RUB"}};
 for(const [index,[field_key,value]] of Object.entries(Object.entries(seed))){
   const r=await fetch(origin+endpoint,{method:"POST",headers:{"X-API-Key":before.owner.key,"X-Idempotency-Key":"fixture-"+index,"Content-Type":"application/json"},body:JSON.stringify({field_key,value,unknown:value===null,observed_at_ms:Date.now()-1000})});assert.equal(r.status,200);
 }
 await page.route("**/*",route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
 await page.goto(origin);
 await page.getByText("Базовое знакомство завершено",{exact:true}).waitFor();
 const initial=await counts();
 await page.locator("details.discovery-known-facts summary").click();
 const edit=async(title)=>{await page.locator(".discovery-fact-row").filter({hasText:title}).getByRole("button",{name:"Уточнить",exact:true}).click();};
 const margin=page.getByRole("textbox",{name:"Маржа, %",exact:true});
 await edit("Маржа, %");
 await margin.fill("41.5");
 let attempts=[],drop="after";
 await page.route("**"+endpoint,async route=>{
  const req=route.request(); attempts.push({key:req.headers()["x-idempotency-key"],body:req.postDataJSON()});
  if(drop==="after"){drop=null;const r=await fetch(origin+endpoint,{method:"POST",headers:{"X-API-Key":req.headers()["x-api-key"],"X-Idempotency-Key":req.headers()["x-idempotency-key"],"Content-Type":"application/json"},body:req.postData()});assert.equal(r.status,200);return route.abort("failed");}
  if(drop==="before"){drop=null;return route.abort("failed");}
  return route.continue();
 });
 await page.getByRole("button",{name:"Сохранить ответ",exact:true}).click();
 await page.getByRole("alert").waitFor();
 await page.getByRole("button",{name:"Проверить текущие факты",exact:true}).click();
 await page.getByText("Текущие факты получены. Для точной квитанции повторите тот же запрос.",{exact:true}).waitFor();
 await page.getByRole("button",{name:"Повторить подтверждение запроса",exact:true}).click();
 await page.getByText("Ответ сохранён и подтверждён.",{exact:true}).waitFor();
 assert.equal(attempts.length,2);assert.deepEqual(attempts[0],attempts[1]);assert.equal((await counts()).facts,initial.facts+1);
 assert.equal(await page.locator(".discovery-fact-row").filter({hasText:"Маржа, %"}).locator("small").textContent(),"41.5");
 // Lost before write: same request commits only once on explicit retry.
 await edit("Маржа, %");await margin.fill("42");drop="before";
 await page.getByRole("button",{name:"Сохранить ответ",exact:true}).click();await page.getByRole("alert").waitFor();
 await page.getByRole("button",{name:"Повторить подтверждение запроса",exact:true}).click();await page.getByText("Ответ сохранён и подтверждён.",{exact:true}).waitFor();
 assert.deepEqual(attempts[2],attempts[3]);assert.equal((await counts()).facts,initial.facts+2);
 // Committed old response lost; independent later same-field correction must survive old replay.
 await edit("Маржа, %");await margin.fill("43");drop="after";
 await page.getByRole("button",{name:"Сохранить ответ",exact:true}).click();await page.getByRole("alert").waitFor();
 const late=await page.evaluate(async({key,endpoint})=>{const r=await fetch(endpoint,{method:"POST",headers:{"X-API-Key":key,"X-Idempotency-Key":crypto.randomUUID(),"Content-Type":"application/json"},body:JSON.stringify({field_key:"economics.margin_pct",value:49,unknown:false,observed_at_ms:Date.now()})});return r.status;},{key:before.owner.key,endpoint});
 assert.equal(late,200);
 await page.getByRole("button",{name:"Повторить подтверждение запроса",exact:true}).click();
 await page.getByText("Запись подтверждена, но текущее значение не изменилось на этот ответ. Проверьте актуальные факты.",{exact:true}).waitFor();
 assert.equal(await page.locator(".discovery-fact-row").filter({hasText:"Маржа, %"}).locator("small").textContent(),"49");
 assert.deepEqual(attempts[4],attempts[6]); assert.equal((await counts()).facts,initial.facts+4);
 // Scope change removes previous business's rendered facts and pending request.
 await edit("Маржа, %");await margin.fill("50");drop="before";
 await page.getByRole("button",{name:"Сохранить ответ",exact:true}).click();await page.getByRole("alert").waitFor();
 await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
 await page.locator("[data-discovery-field-key='identity.display_name']").waitFor();
 assert.equal(await page.getByRole("button",{name:"Повторить подтверждение запроса",exact:true}).count(),0);
 assert.equal(await page.locator(".discovery-fact-row").count(),0);
 assert.deepEqual((await counts()).calls,initial.calls);
 console.log("DISCOVERY_SIGNED_RECOVERY_OK",process.env.PROOF_DESKTOP==="1"?"desktop":"mobile");
}finally{await context.close();await browser.close();}
