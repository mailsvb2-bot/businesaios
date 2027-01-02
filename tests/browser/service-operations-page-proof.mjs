import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const counts=async()=>await fetch(origin.origin+"/__fixture__/counts").then(r=>r.json());
const get=async(query="",scope=config.owner)=>{const r=await fetch(origin.origin+"/business-workspace/commercial/services"+query,{headers:{"X-API-Key":scope.key}});assert.equal(r.status,200);return r.json();};
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 const page=await browser.newPage({viewport:{width:process.env.PROOF_DESKTOP==="1"?1440:390,height:900}});page.setDefaultTimeout(60000);
 page.on("pageerror",e=>console.error("PAGE_ERROR",e.message));page.on("response",r=>{if(r.status()>=400)console.error("HTTP",new URL(r.url()).pathname,r.status())});
 await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
 page.on("dialog",d=>d.accept());
 await page.goto(origin.origin+"/__fixture__/service");
 const panel=page.getByRole("region",{name:"Предложения и записи"});
 const offers=panel.getByLabel("Страницы предложений"),slots=panel.getByLabel("Страницы записей");
 const next=which=>which.getByRole("button",{name:"Далее",exact:true});
 const readers=()=>page.evaluate(()=>window.__serviceReaderCounts);
 await offers.getByText("Страница 1 из 2; всего 53.").waitFor();assert.deepEqual(await readers(),{initial:1,regular:0});
 await next(offers).click();await offers.getByText("Страница 2 из 2; всего 53.").waitFor();
 await offers.getByRole("button",{name:"Назад",exact:true}).click();await offers.getByText("Страница 1 из 2; всего 53.").waitFor();
 assert.deepEqual(await readers(),{initial:1,regular:2},"explicit return to page zero must use the normal reader, not the bootstrap reader");
 await next(offers).click();await offers.getByText("Страница 2 из 2; всего 53.").waitFor();
 await next(slots).click();await slots.getByText("Страница 2 из 2; всего 53.").waitFor();
 await panel.getByRole("region",{name:"Напоминания по записям"}).getByText(/Service 51/).waitFor();
 const tail=await get("?offer_page=1&slot_page=1");assert.equal(tail.offerings.at(-1).id,"offer-52");assert.equal(tail.reminder_review[0].slot_id,"slot-51");assert.ok(tail.action,"canonical signed owner must have write authority");
 await fetch(origin.origin+"/__fixture__/change",{method:"POST"});
 await slots.getByRole("button",{name:"Назад",exact:true}).click();
 await panel.getByText("Каталог или расписание изменились. Возвращаемся к первой странице.").waitFor();await offers.getByText("Страница 1 из 2; всего 54.").waitFor();
 await next(offers).click();await offers.getByText("Страница 2 из 2; всего 54.").waitFor();
 await panel.getByRole("region",{name:"Управление свободным временем"}).waitFor();await panel.getByRole("combobox",{name:"Предложение",exact:true}).selectOption("offer-52");
 const date=new Date(Date.now()+20*86400000).toISOString().slice(0,16);await panel.getByLabel("Начало свободного времени").fill(date);
 await panel.getByLabel("Длительность свободного времени (минут)").fill("60");
 const attempts=[];let lost=true,readback=0;
 page.on("request",r=>{if(new URL(r.url()).searchParams.has("slot_id"))readback++});
 await page.route("**/actions/execute",async route=>{const req=route.request();attempts.push({body:req.postDataJSON(),key:req.headers()["x-idempotency-key"]});if(lost){lost=false;const actual=await route.fetch();assert.equal(actual.status(),200);assert.equal((await actual.json()).status,"verified");return route.abort("failed");}return route.continue();});
 await panel.getByRole("button",{name:"Открыть свободное время"}).click();
 const retry=panel.getByRole("button",{name:"Повторить исходную команду"});await retry.waitFor();await offers.getByText("Страница 1 из 2; всего 54.").waitFor();
 assert.deepEqual(await counts(),{"business-a":54,foreign:0});await retry.click();await panel.getByText("Изменение свободного времени подтверждено и сверено с расписанием.").waitFor();
 assert.equal(attempts.length,2);assert.deepEqual(attempts[0],attempts[1]);assert.equal(readback,1);assert.deepEqual(await counts(),{"business-a":54,foreign:0});
 // The server accepted a second command, but the explicit readback and
 // ordinary list fail. Recover from the known receipt using only the signed
 // exact GET, even while the list is unavailable. Never replay that POST.
 await offers.getByText("Страница 1 из 2; всего 54.").waitFor();
 await panel.getByRole("combobox",{name:"Предложение",exact:true}).selectOption("offer-00");
 await panel.getByLabel("Начало свободного времени").fill(new Date(Date.now()+23*86400000).toISOString().slice(0,16));
 await panel.getByLabel("Длительность свободного времени (минут)").fill("60");
 let exactDown=true,listDown=true,wrongScope=true;
 await page.route("**/business-workspace/commercial/services*",async route=>{
  const url=new URL(route.request().url());
  if(url.searchParams.has("slot_id")){
   if(exactDown){exactDown=false;return route.fulfill({status:503,body:"readback unavailable"});}
   if(wrongScope){wrongScope=false;const actual=await route.fetch();const body=await actual.json();return route.fulfill({response:actual,json:{...body,business_id:"foreign"}});}
   return route.continue();
  }
  if(listDown)return route.fulfill({status:503,body:"list unavailable"});
  return route.continue();
 });
 await panel.getByRole("button",{name:"Открыть свободное время"}).click();
 const exactRetry=panel.getByRole("button",{name:"Сверить подтверждённую команду"});
 await exactRetry.waitFor();await panel.getByText(/Данные предложений и записей недоступны/).waitFor();
 assert.equal(await panel.getByRole("button",{name:"Повторить исходную команду"}).count(),0);
 assert.equal(attempts.length,3);assert.equal(readback,2);assert.deepEqual(await counts(),{"business-a":55,foreign:0});
 await exactRetry.click();await panel.getByText(/Актуальное расписание ещё не сверено/).waitFor();
 assert.equal(attempts.length,3);assert.equal(readback,3);assert.equal(await exactRetry.isEnabled(),true);
 listDown=false;await exactRetry.click();await panel.getByText("Изменение свободного времени подтверждено и сверено с расписанием.").waitFor();
 assert.equal(attempts.length,3);assert.equal(readback,4);assert.deepEqual(await counts(),{"business-a":55,foreign:0});
 console.log("SERVICE_OPERATIONS_KNOWN_RECEIPT_GET_ONLY_OK");
 await page.getByRole("button",{name:"Другой бизнес",exact:true}).click();await offers.getByText("Страница 1 из 1; всего 0.").waitFor();assert.equal(await retry.count(),0);assert.equal((await readers()).initial,2,"new owner may bootstrap once; prior owner never bootstraps again");
 const foreign=await get("?slot_id=slot-51",config.foreign);assert.equal(foreign.slot_readback,null);assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1));
 console.log("SERVICE_OPERATIONS_SIGNED_BROWSER_OK",process.env.PROOF_DESKTOP==="1"?"desktop":"mobile",JSON.stringify(await counts()));
}finally{await browser.close()}
