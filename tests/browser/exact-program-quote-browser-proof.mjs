import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,'https:');assert.equal(origin.hostname,'127.0.0.1');
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+'/__fixture__/scope').then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:['--disable-dev-shm-usage','--ignore-certificate-errors-spki-list='+pin]});
const auth={'X-API-Key':config.owner.key},base=origin.origin+'/business-workspace/commercial';
try{
 for(const [name,width,height,mobile,currency] of [['desktop',1440,900,false,'XTR'],['mobile',390,844,true,'RUB']]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  let unexpected=0, writes=[],loseFirst=true;
  await page.route('**/*',async route=>{const r=route.request(),url=new URL(r.url());if(url.origin!==origin.origin)return route.abort();if(r.method()==='POST'&&url.pathname.endsWith('/commercial/orders')){writes.push(r.postDataJSON());if(loseFirst&&!process.env.PROOF_BASELINE){loseFirst=false;const actual=await route.fetch();assert.equal(actual.status(),200);return route.abort();}return route.continue();}if(r.method()!=='GET'){unexpected++;return route.abort();}return route.continue();});
  try{
   await page.goto(origin.origin);const form=page.getByRole('form',{name:'Подготовить заказ по обращению'});await form.waitFor();
   const lead=form.getByLabel('Обращение клиента'),program=form.getByLabel('Товар, услуга или опубликованная платная программа'),offer=form.getByLabel('Предложение с проверенной серверной ценой'),submit=form.getByRole('button',{name:'Создать заказ и счёт',exact:true});
   const getQuotes=async()=>Object.fromEntries((await page.request.get(base+'/offers/'+config.program_id,{headers:auth}).then(r=>r.json())).offers.map(r=>[r.currency,r]));
   const orderRows=async()=> (await page.request.get(base+'/orders',{headers:auth}).then(r=>r.json())).orders;
   const count=async()=>page.request.get(origin.origin+'/__fixture__/counts').then(r=>r.json());
   const choose=async(id,cur)=>{await lead.selectOption(id);await program.selectOption(config.program_id);await expect(offer).toBeEnabled({timeout:45000});const options=await offer.locator('option').allTextContents();const label=options.find(t=>t.includes('dual')&&(cur==='XTR'?t.includes('XTR'):t.includes('RUB')));assert.ok(label,options);await offer.selectOption({label});await expect(submit).toBeEnabled();};
   const initial=await getQuotes(),before=await count();assert.equal(initial.XTR.offer_id,initial.RUB.offer_id);
   await choose('quote-'+name,currency);
   if(process.env.PROOF_BASELINE){await Promise.all([page.waitForResponse(r=>r.url().endsWith('/commercial/orders')&&r.request().method()==='POST'),submit.click()]);const rows=await orderRows();assert.equal(rows.length,1);console.log('BASELINE_SELECTED_XTR_PERSISTED',rows[0].currency,rows[0].amount_minor,'request_expected_currency',writes[0].currency??'missing');assert.equal(rows[0].currency,'XTR');break;}
   await submit.click();await expect(page.getByRole('alert')).toContainText('Создание счёта не завершено',{timeout:45000});await expect(submit).toBeEnabled();await submit.click();
   await expect(page.getByRole('status')).toContainText('Заказ и счёт сохранены',{timeout:45000});assert.equal(writes.length,2);assert.deepEqual(writes[1],writes[0]);assert.equal(writes[0].currency,currency);assert.equal(writes[0].offer_fingerprint,initial[currency].fingerprint);
   const persisted=(await orderRows()).find(r=>r.lead_id==='quote-'+name);assert.equal(persisted.currency,currency);assert.equal(persisted.amount_minor,initial[currency].amount_minor);assert.equal(persisted.offer_fingerprint,initial[currency].fingerprint);assert.equal(persisted.paid_minor,0);
   const staleCurrency=currency==='XTR'?'RUB':'XTR';await choose('stale-'+name,staleCurrency);await page.request.post(origin.origin+'/__fixture__/price-change/'+staleCurrency);await submit.click();await expect(page.getByRole('alert')).toContainText('Создание счёта не завершено',{timeout:45000});assert.deepEqual(await count(),{orders:before.orders+1,invoices:before.invoices+1});
   assert.equal(writes[2].currency,staleCurrency);assert.equal(writes[2].offer_fingerprint,initial[staleCurrency].fingerprint);assert.equal(unexpected,0);
   console.log('EXACT_PROGRAM_QUOTE_BROWSER_OK',name,currency,'exact_currency quote_fingerprint same_key_lost_ack stale_quote_no_invoice no_payment');
  }finally{await context.close();}
 }
}finally{await browser.close()}
