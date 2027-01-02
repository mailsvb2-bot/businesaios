import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try {
 for (const [name,width] of [["desktop",1440],["mobile",390]]) {
  const page=await browser.newPage({viewport:{width,height:900},isMobile:width===390,hasTouch:width===390});
  page.setDefaultTimeout(45000);
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  const writes=[];page.on("request",r=>{if(r.method()!=="GET")writes.push(r.url());});
  const reportURL=origin.origin+"/business-workspace/commercial/funnel-metrics",headers={"X-API-Key":config[name].key};
  const fresh=async()=>{const r=await page.request.get(reportURL,{headers});assert.equal(r.status(),200);return r.json();};
  try {
   const before=await fresh();assert.equal(before.business_id,config[name].business_id);assert.equal(before.first_party_attribution.money.find(r=>r.offering_id==="product-one").net_recorded_minor,10000);
   assert.equal(before.first_party_attribution.funnels.length,2);assert.equal(before.first_party_attribution.external_conversion_sent,false);
   await page.goto(origin.origin+"/?case="+name);
   const panel=page.getByRole("region",{name:"Заказы и платежи"});const section=panel.getByRole("region",{name:"Атрибуция продаж"});
   const refresh=panel.getByRole("button",{name:"Обновить",exact:true});const attribution=section.getByRole("button",{name:"Проверить атрибуцию и экономику"});
   await expect(refresh).toBeEnabled();await attribution.click();
   const filter=section.getByRole("combobox");await expect(filter).toBeVisible();await filter.selectOption("product-one");
   const first=section.locator("li").filter({hasText:"product-one ·"});await expect(first).toContainText(/Чистая сумма учёта 100,00 RUB/);
   const changed=await page.request.post(origin.origin+"/__fixture__/change/"+name+"/1");assert.equal(changed.status(),200);
   const after=await fresh();const row=after.first_party_attribution.money.find(r=>r.offering_id==="product-one");assert.equal(row.refunded_minor,2500);assert.equal(row.net_recorded_minor,7500);
   assert.ok(after.first_party_attribution.money.some(r=>r.offering_id==="product-three"&&r.net_recorded_minor===33000));
   assert.equal(after.first_party_attribution.funnels.length,3);assert.equal(after.first_party_attribution.profit_minor,null);assert.equal(after.first_party_attribution.external_conversion_sent,false);
   await refresh.click();
   await expect(filter).toHaveValue("product-one",{timeout:10000});await expect(first).toContainText(/Чистая сумма учёта 75,00 RUB/,{timeout:10000});
   // Delay an independently obtained actual signed response, so a global refresh must supersede it.
   let release,observed,delivered;const waiting=new Promise(r=>observed=r),hold=new Promise(r=>release=r),delivery=new Promise(r=>delivered=r);
   let once=true;await page.route(reportURL,async route=>{if(!once)return route.continue();once=false;const response=await route.fetch();observed();await hold;await route.fulfill({response});delivered();});
   await attribution.click();await waiting;
   const second=await page.request.post(origin.origin+"/__fixture__/change/"+name+"/2");assert.equal(second.status(),200);
   const latest=await fresh();assert.equal(latest.first_party_attribution.money.find(r=>r.offering_id==="product-one").net_recorded_minor,5000);
   await refresh.click();
   try {
    await expect(filter).toHaveValue("product-one",{timeout:10000});await expect(first).toContainText(/Чистая сумма учёта 50,00 RUB/,{timeout:10000});
   } finally {release();}
   await delivery;
   await expect.poll(()=>page.evaluate(()=>window.fixtureReportReads.slice(-2))).toEqual([5000,7500]);
   await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
   await expect(first).toContainText(/Чистая сумма учёта 50,00 RUB/);
   await filter.selectOption("");await expect(section.locator("li").filter({hasText:"product-three ·"})).toContainText(/330,00 RUB/);
   await expect(section.getByText(/Кампания campaign-product-three:/)).toBeVisible();
   // A failed fresh read must never leave the old totals looking current.
   await page.route(reportURL,route=>route.abort(),{times:1});
   await refresh.click();
   await expect(section.getByRole("alert")).toContainText("прежние суммы скрыты");
   await expect(filter).toBeHidden();await expect(first).toBeHidden();
   await attribution.click();await expect(first).toContainText(/Чистая сумма учёта 50,00 RUB/);
   // Another legitimate business becomes the current scope; previous report is not retained.
   await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
   await expect(refresh).toBeEnabled();await expect(filter).toBeHidden();await expect(first).toBeHidden();
   assert.deepEqual(writes,[]);
   console.log("ATTRIBUTION_REFRESH_OWNER_BROWSER_OK",name,width);
  } finally {await page.close();}
 }
}finally{await browser.close();}
