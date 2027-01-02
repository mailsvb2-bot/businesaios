import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");
assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;
assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const headers={"X-API-Key":config.owner.key}, commercial=origin.origin+"/business-workspace/commercial";
const enroll=origin.origin+"/business-workspace/programs/"+config.program_id+"/enrollments";
const counts=()=>fetch(origin.origin+"/__fixture__/counts").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,
  args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const [name,width] of [["desk",1440],["mobile",390]]){
  const before=await counts(), expected=config.orders[name];
  const orderResponse=await fetch(commercial+"/orders/"+expected.order_id,{headers});
  assert.equal(orderResponse.status,200);
  const order=await orderResponse.json();
  assert.equal(order.provider_verified,true);
  assert.equal(order.current_payment_eligible,true);
  const context=await browser.newContext({viewport:{width,height:900},isMobile:width===390,hasTouch:width===390});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  const writes=[],reads=[];
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  await page.route("**/enrollments",async route=>{
   if(route.request().method()==="POST"){
    writes.push(route.request().postDataJSON());
    const actual=await route.fetch();assert.equal(actual.status(),200);
    const payload=await actual.json();
    assert.equal(payload.commercial_order_id,expected.order_id);
    assert.equal(payload.customer_id,expected.customer_id);
    assert.equal(payload.status,"awaiting_delivery");
    return route.abort();
   }
   reads.push("GET");
   if(!process.env.PROOF_BASELINE && name==="mobile" && writes.length===1 && reads.length===2)return route.abort();
   return route.continue();
  });
  const panel=page.getByRole("region",{name:"Заказы и платежи"});
  const show=async()=>{
   await page.goto(origin.origin);
   const options=panel.locator("li > button[aria-expanded]").filter({hasText:/RUB ·|XTR ·/});
   const orders=await fetch(commercial+"/orders",{headers}).then(r=>r.json());
   const idx=orders.orders.findIndex(o=>o.order_id===expected.order_id);
   assert.ok(idx>=0);await expect(options).toHaveCount(orders.orders.length);
   await expect(options.nth(idx)).toBeVisible();
   await options.nth(idx).click();
   await expect(panel.getByText(expected.order_id,{exact:false})).toBeVisible();
  };
  await show();
  await panel.getByRole("button",{name:"Открыть участнику уроки",exact:true}).click();
  if(process.env.PROOF_BASELINE){
   await expect(panel.getByRole("alert")).toContainText("Зачисление по этому заказу не подтверждено");
   assert.equal(reads.length,0);
  }else{
   if(name==="mobile"){
    await expect(panel.getByRole("alert")).toContainText("Зачисление не удалось сверить");
    assert.equal(writes.length,1);
    await panel.getByRole("button",{name:"Сверить зачисление",exact:true}).click();
   }
   await expect(panel.getByRole("status")).toContainText("Зачисление подтверждено");
   await expect(panel.getByRole("status")).toContainText("Доставка уроков не подтверждена");
   assert.ok(reads.length>=1);
  }
  assert.deepEqual(writes,[{customer_id:expected.customer_id,order_id:expected.order_id}]);
  const after=await counts();
  assert.equal(after.enrollments.length,before.enrollments.length+1);
  assert.equal(after.orders,before.orders);assert.equal(after.invoices,before.invoices);assert.deepEqual(after.calls,before.calls);
  const saved=after.enrollments.filter(r=>r.customer_id===expected.customer_id);
  assert.equal(saved.length,1);assert.equal(saved[0].commercial_order_id,expected.order_id);
  assert.equal(saved[0].status,"awaiting_delivery");assert.ok(saved[0].progress.every(p=>p.status==="pending"));
  const denied=await fetch(enroll,{headers:{"X-API-Key":config.other.key}});assert.equal(denied.status,404);
  if(!process.env.PROOF_BASELINE){
   await show();
   await panel.getByRole("button",{name:"Открыть участнику уроки",exact:true}).click();
   await expect(panel.getByRole("status")).toContainText("Зачисление подтверждено");
   assert.equal(writes.length,1);
   assert.deepEqual(await counts(),after);
  }
  console.log(process.env.PROOF_BASELINE?"PAID_EVENT_ENROLLMENT_BASELINE_FALSE_NEGATIVE":"PAID_EVENT_ENROLLMENT_VERIFIED",name,width,"one committed enrollment, no payment or delivery");
  await context.close();
 }
}finally{await browser.close();}
