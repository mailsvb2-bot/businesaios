import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");
assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;
assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const endpoint=origin.origin+"/business-workspace/commercial";
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,chromiumSandbox:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const [name,width] of [["desktop",1440],["mobile",390]]){
  const sc=config[name],headers={"X-API-Key":sc.key};
  const get=async path=>{const r=await fetch(endpoint+path,{headers});assert.equal(r.status,200);return r.json();};
  const counts=()=>fetch(origin.origin+"/__fixture__/counts/"+name).then(r=>r.json());
  const first=await get("/services"), second=await get("/services?offer_page=1");
  assert.equal(first.offerings.length,50);assert.equal(first.offers_total,52);assert.equal(second.offerings.length,2);
  assert.equal(first.view_revision,second.view_revision);
  const target=second.offerings.find(row=>row.id===sc.target);assert.ok(target?.quote);assert.equal(target.quote.amount_minor,105100);
  const context=await browser.newContext({viewport:{width,height:900},isMobile:width===390,hasTouch:width===390});
  const page=await context.newPage();page.setDefaultTimeout(20000);
  const writes=[];
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  page.on("request",r=>{if(r.method()==="POST"&&r.url()===endpoint+"/orders")writes.push(r.postDataJSON());});
  await page.goto(origin.origin+"?case="+name);
  const form=page.getByRole("form",{name:"Подготовить заказ по обращению"});
  const product=form.getByLabel("Товар, услуга или опубликованная платная программа");
  const price=form.getByLabel("Предложение с проверенной серверной ценой");
  const submit=form.getByRole("button",{name:"Создать заказ и счёт"});
  const value="offering:"+sc.target;
  const pagination=form.getByRole("group",{name:"Страницы каталога товаров и услуг"});
  await expect(product.locator("option").filter({hasText:"Service "+name+" 00"})).toHaveCount(1);
  assert.equal(await product.locator('option[value="'+value+'"]').count(),0);
  if(process.env.PROOF_BASELINE){
    assert.equal(await pagination.count(),0);
    console.log("SALES_OFFER_PAGE_BASELINE_MISSING",name,width,"canonical second page priced item cannot be selected");
    await context.close();continue;
  }
  await expect(pagination).toContainText("Страница 1 из 2");
  const next=pagination.getByRole("button",{name:"Следующая страница предложений"});
  const previous=pagination.getByRole("button",{name:"Предыдущая страница предложений"});
  await form.getByLabel("Обращение клиента").selectOption(sc.lead_id);
  await product.selectOption({label:"Service "+name+" 00"});
  if(name==="mobile"){
    // A lost page read must hide stale selectable quotes. Recovery is an ordinary GET.
    await page.route(endpoint+"/services?offer_page=1",route=>route.abort(),{times:1});
    await next.click();
    await expect(form.getByText(/Каталог товаров и услуг не подтверждён/)).toBeVisible();
    await expect(product.locator("option").filter({hasText:"Service "+name+" 00"})).toHaveCount(0);
    await expect(submit).toBeDisabled();
    await page.getByRole("region",{name:"Заказы и платежи"}).getByRole("button",{name:"Обновить",exact:true}).click();
    await expect(pagination).toContainText("Страница 1 из 2");
    await product.selectOption({label:"Service "+name+" 00"});
  }
  // Catalog mutation is synthetic, occurring independently after the first page read.
  assert.equal((await page.request.post(origin.origin+"/__fixture__/change/"+name)).status(),200);
  await next.click();
  await expect(pagination).toContainText("Страница 1 из 2");
  await expect(pagination).toContainText("Каталог изменился");
  await expect(product.locator("option").filter({hasText:"A new first offering"})).toHaveCount(1);
  await expect(product).toHaveValue("");
  await expect(submit).toBeDisabled();
  await next.click();
  await expect(pagination).toContainText("Страница 2 из 2");
  await expect(next).toBeDisabled();await expect(previous).toBeEnabled();
  await product.selectOption(value);
  await price.selectOption(sc.target);
  await expect(submit).toBeEnabled();
  const before=await counts();
  await submit.click();
  await expect(page.getByText(/Заказ и счёт сохранены/)).toBeVisible();
  assert.equal(writes.length,1);assert.equal(writes[0].offering_id,sc.target);
  assert.equal(writes[0].offer_fingerprint,target.quote.fingerprint);
  const orders=await get("/orders"),order=orders.orders.find(row=>row.offering_id===sc.target);
  assert.equal(order.offer_fingerprint,target.quote.fingerprint);assert.equal(order.amount_minor,105100);
  assert.equal(order.invoice_status,"issued");assert.equal(order.paid_minor,0);assert.equal(order.checkout_supported,false);
  assert.deepEqual(await counts(),{orders:before.orders+1,invoices:before.invoices+1});
  await expect(pagination).toContainText("Страница 1 из 2");
  // A real delayed response from the old scope cannot populate the new scope.
  let gotPage,releasePage,settledPage;
  const arrived=new Promise(resolve=>gotPage=resolve),released=new Promise(resolve=>releasePage=resolve);
  const settled=new Promise(resolve=>settledPage=resolve);
  await page.route(endpoint+"/services?offer_page=1",async route=>{
    try{const response=await route.fetch();assert.equal(response.status(),200);gotPage();await released;await route.fulfill({response});}
    finally{settledPage();}
  },{times:1});
  await next.click();await arrived;
  await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
  try{await expect(product.locator("option").filter({hasText:"Service foreign 00"})).toHaveCount(1);}
  finally{releasePage();}
  await settled;
  await expect(product.locator('option[value="'+value+'"]')).toHaveCount(0);await expect(submit).toBeDisabled();
  await expect(pagination).toContainText("Страница 1 из 1");
  assert.equal(writes.length,1);
  console.log("SALES_OFFER_PAGE_VERIFIED",name,width,"new catalog revision, page two exact quote, one unpaid order and no foreign selection");
  await context.close();
 }
}finally{await browser.close();}
