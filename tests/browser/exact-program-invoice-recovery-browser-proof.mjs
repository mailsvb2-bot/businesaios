import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,'https:');assert.equal(origin.hostname,'127.0.0.1');
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+'/__fixture__/scope').then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:['--disable-dev-shm-usage','--ignore-certificate-errors-spki-list='+pin]});
const auth={'X-API-Key':config.owner.key},base=origin.origin+'/business-workspace/commercial';
try{
 for(const [name,width,height,mobile,currency,operation] of [['desktop',1440,900,false,'XTR','create'],['mobile',390,844,true,'RUB','issue']]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  page.on('pageerror',err=>console.log('BROWSER_ERROR',String(err).slice(0,200)));
  let unexpected=0,orders=[],recoveries=[],readbacks=0,recovering=false;
  await page.route('**/*',async route=>{
   const r=route.request(),url=new URL(r.url());
   if(url.origin!==origin.origin)return route.abort();
   if(r.method()==='POST'&&url.pathname.endsWith('/commercial/orders')){orders.push(r.postDataJSON());return route.continue();}
   if(r.method()==='POST'&&url.pathname.endsWith('/recover-invoice')){
    recoveries.push(r.postDataJSON());const actual=await route.fetch();assert.equal(actual.status(),200);
    recovering=true;return route.abort(); // committed write; client acknowledgement lost
   }
   if(r.method()!=='GET'){unexpected++;return route.abort();}
   if(recovering&&/\/commercial\/orders\/[^/]+$/.test(url.pathname))readbacks++;
   return route.continue();
  });
  const form=page.getByRole('form',{name:'Подготовить заказ по обращению'});
  const lead=form.getByLabel('Обращение клиента'),program=form.getByLabel('Товар, услуга или опубликованная платная программа'),offer=form.getByLabel('Предложение с проверенной серверной ценой'),submit=form.getByRole('button',{name:'Создать заказ и счёт',exact:true});
  const count=async()=>page.request.get(origin.origin+'/__fixture__/counts').then(r=>r.json());
  const rows=async()=>page.request.get(base+'/orders',{headers:auth}).then(r=>r.json()).then(r=>r.orders);
  const quotes=async()=>Object.fromEntries((await page.request.get(base+'/offers/'+config.program_id,{headers:auth}).then(r=>r.json())).offers.map(r=>[r.currency,r]));
  const choose=async()=>{
   await lead.selectOption('quote-'+name);await program.selectOption(config.program_id);
   await expect(offer).toBeEnabled();const labels=await offer.locator('option').allTextContents();
   const label=labels.find(t=>t.includes('dual')&&t.includes(currency));assert.ok(label,labels);
   await offer.selectOption({label});
  };
  try{
   await page.goto(origin.origin);try{await form.waitFor();}catch(e){console.log('VISIBLE_TEXT',(await page.locator('body').innerText()).slice(0,500));throw e;}await choose();
   const before=await count(),original=(await quotes())[currency];
   await expect(submit).toBeEnabled();
   assert.equal((await page.request.post(origin.origin+'/__fixture__/interrupt-next/'+operation)).status(),200);
   await submit.click();await expect(page.getByRole('alert')).toContainText('Создание счёта не завершено');
   const saved=(await rows()).find(r=>r.lead_id==='quote-'+name);
   assert.equal(orders.length,1);assert.equal(saved.currency,currency);
   assert.equal(saved.amount_minor,original.amount_minor);assert.equal(saved.offer_fingerprint,original.fingerprint);
   assert.equal(saved.invoice_status,operation==='create'?'not_created':'draft');
   assert.equal(saved.provider_verified,false);assert.equal(saved.current_payment_eligible,false);
   assert.deepEqual(await count(),{orders:before.orders+1,invoices:before.invoices+(operation==='issue'?1:0)});
   assert.equal((await page.request.post(origin.origin+'/__fixture__/price-change/'+currency)).status(),200);
   await page.reload();await form.waitFor();await choose();
   await expect(submit).toBeDisabled();
   await expect(form.getByText('активный заказ.',{exact:false})).toBeVisible();
   const card=page.locator('button[aria-expanded]').filter({hasText:new RegExp(currency+' · Исходный счёт не завершён')});
   await expect(card).toHaveCount(1);await card.click();
   const recover=page.getByRole('button',{name:'Восстановить исходный счёт'});await recover.waitFor();
   await expect(page.getByRole('button',{name:'Проверить атрибуцию',exact:true})).toBeDisabled();
   page.once('dialog',d=>d.dismiss());await recover.click();assert.equal(recoveries.length,0);
   page.once('dialog',d=>d.accept());await recover.click();
   await expect(page.getByText('Исходный счёт восстановлен. Оплата не подтверждена.',{exact:true})).toBeVisible();
   assert.equal(recoveries.length,1);assert.deepEqual(recoveries[0],{});assert.ok(readbacks>=1);
   const restored=(await rows()).find(r=>r.order_id===saved.order_id);
   for(const key of ['invoice_id','offer_fingerprint','amount_minor','currency','offer_id','program_id','lead_id','customer_id'])assert.equal(restored[key],saved[key],key);
   assert.equal(restored.invoice_status,'issued');assert.equal(restored.paid_minor,0);assert.equal(restored.provider_verified,false);assert.equal(restored.current_payment_eligible,false);
   assert.deepEqual(await count(),{orders:before.orders+1,invoices:before.invoices+1});
   assert.equal(orders.length,1);assert.equal(unexpected,0);
   console.log('EXACT_PROGRAM_INVOICE_RECOVERY_BROWSER_OK',name,currency,operation,'reload exact original quote lost_ack no_payment no_duplicate');
  }finally{await context.close();}
 }
}finally{await browser.close();}
