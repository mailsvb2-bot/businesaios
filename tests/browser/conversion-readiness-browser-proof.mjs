import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const { chromium, expect } = await import(pathToFileURL(process.env.PW_MODULE));
const origin = new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const tlsPin=process.env.PROOF_TLS_PIN;assert.match(tlsPin,/^[A-Za-z0-9+/]{43}=$/);
const config = await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,args:["--no-sandbox","--disable-dev-shm-usage", "--ignore-certificate-errors-spki-list="+tlsPin]});
try {
 for (const [name,width,height,mobile] of [["desktop",1280,900,false],["mobile",390,844,true]]) {
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:"America/New_York"});
  const page=await context.newPage();page.setDefaultTimeout(20000);
  const writes=[];
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  page.on("request",r=>{if(r.method()==="POST" && !r.url().includes("/__fixture__/"))writes.push(r.url());});
  const path="/business-workspace/commercial/orders/"+config.order_id+"/attribution";
  const panel=page.getByRole("region",{name:"Заказы и платежи"});
  const order=panel.getByRole("button",{name:/400,00 RUB|400,00|400 RUB|400\s*₽/});
  const review=panel.getByRole("button",{name:"Проверить атрибуцию",exact:true});
  const status=panel.getByLabel("Готовность подтверждённой конверсии");
  const fixture=async name=>assert.equal((await page.request.post(origin.origin+"/__fixture__/"+name)).status(),200);
  const open=async()=>{await order.waitFor({state:"visible"}); if(await order.getAttribute("aria-expanded")!=="true") await order.click();};
  const read=async()=>{const response=page.waitForResponse(r=>r.url().endsWith(path)&&r.request().method()==="GET");try {await review.click();} catch(error) {void response.catch(()=>{});throw error;}const result=await response;assert.equal(result.status(),200);return (await result.json()).payload.conversion_export;};
  const refresh=async()=>{await panel.getByRole("button",{name:"Обновить",exact:true}).click();await open();};
  try {
   await page.goto(origin.origin);await open();
   if(name==="desktop") {
    const unpaid=await read();assert.equal(unpaid.first_party_candidate.status,"blocked");await expect(status).toContainText("Нет подтверждённой оплаты");
    await fixture("capture");await refresh();const paid=await read();assert.equal(paid.first_party_candidate.status,"blocked");await expect(status).toContainText("Нет подтверждённого исполнения");
    await fixture("complete");await refresh();
   }
   const ready=await read();assert.equal(ready.first_party_candidate.status,"verified_first_party");assert.equal(ready.sent,false);
   await expect(status).toContainText("Внутренний результат подтверждён");await expect(status).toContainText(ready.first_party_candidate.dedup_key);
   const summary=status.getByText("Доступность передачи по площадкам",{exact:true});await summary.scrollIntoViewIfNeeded();
   const geometry=await summary.evaluate(el=>{const r=el.getBoundingClientRect(),at=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return {viewport:innerWidth,document:document.documentElement.scrollWidth,hit:!!at&&el.contains(at)};});
   assert.ok(geometry.viewport<=width+1&&geometry.document<=width+1&&geometry.hit,JSON.stringify(geometry));
   await summary.click();await expect(status).toContainText("Конкретный рекламный аккаунт для получения конверсий не верифицирован");
   const before=await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());
   assert.deepEqual(await read(),ready);const after=await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());assert.deepEqual(before,after);
   // Hold an actual authenticated response, switch business before releasing it.
   let release, captured, completed;const held=new Promise(resolve=>{release=resolve;});const fetched=new Promise(resolve=>{captured=resolve;});const handled=new Promise(resolve=>{completed=resolve;});
   await page.route("**/attribution",async route=>{const response=await route.fetch();assert.equal(response.status(),200);captured();await held;await route.fulfill({response});completed();});
   try {
    await review.click();await fetched;await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
    await expect(panel.getByText("Подтверждённых коммерческих заказов пока нет.",{exact:true})).toBeVisible();
   } finally {release();}
   await handled;await page.unroute("**/attribution");
   await expect(status).toHaveCount(0);assert.equal((await page.request.get(origin.origin+path,{headers:{"X-API-Key":config.other.key}})).status(),404);
   await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();await open();assert.deepEqual(await read(),ready);
   if(name==="mobile") {
    await fixture("reverse");await refresh();const blocked=await read();assert.equal(blocked.first_party_candidate.status,"blocked");assert.equal(blocked.first_party_candidate.dedup_key,null);await expect(status).toContainText("Актуальность оплаты не подтверждена");await expect(status).not.toContainText(ready.first_party_candidate.dedup_key);
   }
   assert.deepEqual(writes,[]);console.log("CONVERSION_READINESS_BROWSER_OK",name,"canonical API, scoped current owner, replay, no external write");
  } finally {await context.close();}
 }
} finally {await browser.close();}
