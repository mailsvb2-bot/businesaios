import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,args:["--no-sandbox","--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try {
 for(const [name,width,height,mobile,key,price] of [["desktop",1280,900,false,"create","2 800,00 RUB"],["mobile",390,844,true,"issue","3 200,00 RUB"]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:"America/New_York"});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  const writes=[];await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  page.on("request",r=>{if(r.method()==="POST"&&!r.url().includes("/__fixture__/"))writes.push(r.postDataJSON());});
  const base=origin.origin+"/business-workspace/commercial/orders/"+config.orders[key].order_id;
  const headers={"X-API-Key":config.owner.key};
  const panel=page.getByRole("region",{name:"Заказы и платежи"});
  const order=panel.getByRole("button",{name:price+" · Исходный счёт не завершён",exact:true});
  const read=async()=>{const r=await page.request.get(base,{headers});assert.equal(r.status(),200);return await r.json();};
  try {
   // A new document has no prior purchase key or local request state.
   await page.goto(origin.origin);await order.waitFor({state:"visible"});await page.reload();await order.waitFor({state:"visible"});
   const old=await read();assert.equal(old.invoice_status,key==="create"?"not_created":"draft");
   assert.equal(old.amount_minor,config.orders[key].amount_minor);assert.equal(old.provider_verified,false);
   await order.click();const recover=panel.getByRole("button",{name:"Восстановить исходный счёт",exact:true});
   const countsBefore=await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());
   page.once("dialog", dialog=>{assert.match(dialog.message(),/Новый заказ не создаётся/);void dialog.dismiss();});
   await recover.click();assert.equal(writes.length,0);
   let ack;await page.route("**/recover-invoice",async route=>{const response=await route.fetch();ack=await response.json();assert.equal(response.status(),200,JSON.stringify(ack));await route.abort();});
   page.once("dialog", dialog=>void dialog.accept());
   await recover.click();
   await panel.getByText("Исходный счёт восстановлен. Оплата не подтверждена.",{exact:true}).waitFor({state:"visible"});
   await page.unroute("**/recover-invoice");assert.deepEqual(writes,[{}]);
   const saved=await read();assert.deepEqual(saved,ack);
   for(const field of ["order_id","invoice_id","offering_id","customer_id","lead_id","amount_minor","currency"])assert.equal(saved[field],old[field]);
   assert.equal(saved.invoice_status,"issued");assert.equal(saved.paid_minor,0);assert.equal(saved.provider_verified,false);
   assert.equal(saved.current_payment_eligible,false);assert.equal(saved.checkout_supported,false);assert.equal(saved.fulfilment_supported,false);
   const countsAfter=await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());
   assert.equal(countsAfter.orders,countsBefore.orders);assert.equal(countsAfter.invoices,countsBefore.invoices+(key==="create"?1:0));
   await page.reload();const issued=panel.getByRole("button",{name:price+" · Счёт выставлен, оплата не подтверждена",exact:true});
   await issued.waitFor({state:"visible"});await issued.click();await expect(recover).toHaveCount(0);await expect(panel.getByRole("button",{name:"Получить ссылку PSP",exact:true})).toHaveCount(0);
   assert.equal((await page.request.post(base+"/recover-invoice",{headers:{"X-API-Key":config.other.key},data:{}})).status(),404);
   console.log("OFFERING_INVOICE_RECOVERY_BROWSER_OK",name,"exact original quote and invoice ID, lost ACK recovered, no duplicate/payment/fulfilment");
  } finally {await context.close();}
 }
} finally {await browser.close();}
