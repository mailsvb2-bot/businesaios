import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const { chromium }=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const [width,mobile] of [[1440,false],[390,true]]){
  const context=await browser.newContext({viewport:{width,height:900},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(30000);
  const writes=[];page.on("request",r=>{if(r.method()!=="GET")writes.push(r.url())});
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  await page.goto(origin.origin+"/__fixture__/repeat");
  const panel=page.getByRole("region",{name:"Заказы и платежи"});const history=panel.getByRole("region",{name:"История действий по гипотезам роста"});
  const read=async()=>{const response=page.waitForResponse(r=>r.url().endsWith("/commercial/funnel-metrics"));await panel.getByRole("button",{name:"Проверить показатели"}).click();const actual=await response;assert.equal(actual.status(),200);return await actual.json();};
  const data=await read();const [record]=data.mature_growth_work.rows;assert.deepEqual([record.captured_orders,record.currently_eligible_orders,record.unconfirmed_capture_orders],[1,0,2]);assert.ok(data.observed_at_ms>record.window_end_ms);
  await history.getByText("Последующих подтверждённых оплат: 1; актуально подтверждённых заказов: 0.",{exact:true}).waitFor();
  await history.getByText("Заказов без пригодного подтверждения оплаты в окне: 2. Это не доказанные потери.",{exact:true}).waitFor();
  assert.equal(await history.getByText(/окно наблюдения ещё открыто/).count(),0);
  assert.equal(record.unconfirmed_capture_order_ids.length,2);
  const selectedOrder=record.unconfirmed_capture_order_ids[0];
  const evidence=page.waitForResponse(r=>r.url().endsWith("/commercial/orders/"+selectedOrder+"/attribution"));
  await history.getByRole("button",{name:"Сверить доказательства заказа № "+selectedOrder.slice(-8)}).click();
  const signedEvidence=await evidence;assert.equal(signedEvidence.status(),200);assert.equal((await signedEvidence.json()).payload.chain.conversion,selectedOrder);
  await panel.getByLabel("Доказательства коммерческого результата").getByText(/Платёж по связанному заказу/).waitFor();
  await read();await history.getByText(/Заказов без пригодного подтверждения оплаты в окне: 2/).waitFor();
  // Compatible old response must not display an unproven numerical outcome.
  await page.route("**/commercial/funnel-metrics",async route=>{const response=await route.fetch();const json=await response.json();delete json.mature_growth_work.rows[0].unconfirmed_capture_orders;delete json.mature_growth_work.rows[0].unconfirmed_capture_order_ids;await route.fulfill({json});});
  await read();await history.getByText(/Точная хронология платежей не подтверждена/).waitFor();assert.equal(await history.getByText(/Последующих подтверждённых оплат/).count(),0);
  await page.unroute("**/commercial/funnel-metrics");
  await page.route("**/commercial/funnel-metrics",async route=>{const response=await route.fetch();const json=await response.json();json.mature_growth_work.rows[0].unconfirmed_capture_orders=-1;await route.fulfill({json});});
  await read();await panel.getByText(/Данные не подтверждены/).waitFor();assert.equal(await history.count(),0);
  await page.unroute("**/commercial/funnel-metrics");
  await page.getByRole("button",{name:"Другой бизнес",exact:true}).click();
  const foreign=await read();assert.equal(foreign.business_id,"foreign");assert.deepEqual(foreign.mature_growth_work.rows,[]);
  await history.getByText(/Пока нет записанных действий/).waitFor();assert.equal(writes.length,0);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1));
  console.log("GROWTH_WORK_CAPTURE_SIGNED_BROWSER_OK",mobile?"mobile":"desktop","known_in_window reversed late_ledger_evidence manual_unknown compatible_legacy signed_order_evidence_navigation exact_scope zero_writes");
  await context.close();
 }
}finally{await browser.close()}
