import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");
assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;
assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const [width,mobile] of [[1440,false],[390,true]]){
  const context=await browser.newContext({viewport:{width,height:900},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(30000);
  let writes=0,unexpected=0;
  await page.route("**/*",route=>{
   if(new URL(route.request().url()).origin!==origin.origin){unexpected++;return route.abort();}
   if(route.request().method()!=="GET"){writes++;return route.abort();}
   return route.continue();
  });
  await page.goto(origin.origin+"/__fixture__/repeat");
  const history=page.getByRole("region",{name:"История действий по гипотезам роста"});
  const show=page.getByRole("button",{name:"Проверить показатели",exact:true});
  const read=page.waitForResponse(r=>r.url().endsWith("/commercial/funnel-metrics"));
  await show.click();
  const response=await read;assert.equal(response.status(),200);
  const first=(await response.json()).mature_growth_work;
  const [record]=first.rows;
  assert.equal(record.unconfirmed_capture_orders,24);
  assert.equal(record.unconfirmed_capture_order_ids.length,20);
  await history.getByText("Заказы: страница 1 из 2.",{exact:true}).waitFor();
  const next=page.waitForResponse(r=>r.url().includes("growth_capture_page=1"));
  await history.getByRole("button",{name:"Следующие заказы",exact:true}).click();
  const result=await next;assert.equal(result.status(),200);
  const detail=(await result.json()).mature_growth_work;
  assert.equal(detail.history_page.revision,first.history_page.revision);
  assert.deepEqual(detail.capture_page,{work_fact_id:record.work_fact_id,page:1,total:24});
  assert.equal(detail.rows[0].unconfirmed_capture_order_ids.length,4);
  assert.equal(new Set([...record.unconfirmed_capture_order_ids,...detail.rows[0].unconfirmed_capture_order_ids]).size,24);
  await history.getByText("Заказы: страница 2 из 2.",{exact:true}).waitFor();
  await expect(history.getByRole("button",{name:"Следующие заказы",exact:true})).toBeDisabled();
  const selectedOrder=detail.rows[0].unconfirmed_capture_order_ids[3];
  const evidence=page.waitForResponse(r=>r.url().endsWith("/commercial/orders/"+selectedOrder+"/attribution"));
  await history.getByRole("button",{name:"Сверить доказательства заказа № "+selectedOrder.slice(-8),exact:true}).click();
  const signed=await evidence;assert.equal(signed.status(),200);assert.equal((await signed.json()).payload.chain.conversion,selectedOrder);
  await page.getByLabel("Доказательства коммерческого результата").getByText(/Платёж по связанному заказу/).waitFor();
  await show.click();await history.getByText("Заказы: страница 1 из 2.",{exact:true}).waitFor();
  await page.getByRole("button",{name:"Другой бизнес",exact:true}).click();await show.click();
  await history.getByText(/Пока нет записанных действий/).waitFor();
  assert.equal(writes,0);assert.equal(unexpected,0);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1));
  console.log("GROWTH_CAPTURE_DETAIL_SIGNED_BROWSER_OK",mobile?"mobile":"desktop","24 exact orders, hidden page, attribution, other scope, zero writes");
  await context.close();
 }
}finally{await browser.close();}
