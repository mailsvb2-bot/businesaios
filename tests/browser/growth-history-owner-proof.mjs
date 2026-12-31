import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,'https:');assert.equal(origin.hostname,'127.0.0.1');
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:['--disable-dev-shm-usage','--ignore-certificate-errors-spki-list='+pin]});
try{
 for(const [name,width,height,mobile] of [['desktop',1440,900,false],['mobile',390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:'Europe/Berlin'});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  let writes=0,unexpected=0;
  await page.route('**/*',route=>{if(new URL(route.request().url()).origin!==origin.origin){unexpected++;return route.abort();}if(route.request().method()!=='GET'){writes++;return route.abort();}return route.continue();});
  try{
   const cfg=await (await page.request.get(origin.origin+'/__fixture__/scope')).json();
   const metrics=origin.origin+'/business-workspace/commercial/funnel-metrics',headers={'X-API-Key':cfg.owner.key};
   const one=await (await page.request.get(metrics,{headers})).json();
   const revision=one.mature_growth_work.history_page.revision;
   const two=await (await page.request.get(metrics+'?growth_history_page=1&growth_history_revision='+revision,{headers})).json();
   assert.equal(two.mature_growth_work.rows.length,3);
   const target=two.mature_growth_work.rows.find(r=>r.qualification_fact_id===null);assert.ok(target);
   await page.goto(origin.origin);
   const show=page.getByRole('button',{name:'Проверить показатели',exact:true});
   const history=page.getByRole('region',{name:'История действий по гипотезам роста',exact:true});
   const title='Обращение № '+target.lead_id.slice(-8);
   await show.click();await history.getByText('Страница 1 из 2; всего действий 53.',{exact:true}).waitFor();
   await expect(history.getByText(title,{exact:true})).toHaveCount(0);
   await history.getByRole('button',{name:'Далее',exact:true}).click();
   await history.getByText('Страница 2 из 2; всего действий 53.',{exact:true}).waitFor();
   const card=history.locator('article').filter({hasText:title});
   const readback=page.waitForResponse(r=>r.url().includes('/leads/'+target.lead_id+'/context')&&r.request().method()==='GET');
   await card.getByRole('button',{name:'Открыть обращение из истории',exact:true}).click();
   const actual=await readback;assert.equal(actual.status(),200);assert.equal((await actual.json()).lead_id,target.lead_id);
   await expect(page.getByLabel('Работа с лидом')).toBeVisible();
   assert.equal((await page.request.post(origin.origin+'/__fixture__/concurrent-growth/'+target.lead_id)).status(),200);
   await history.getByRole('button',{name:'Назад',exact:true}).click();
   await page.getByText(/Страница истории не подтверждена. Обновите показатели/).waitFor();
   await expect(history).toHaveCount(0);
   await show.click();await history.getByText('Страница 1 из 2; всего действий 53.',{exact:true}).waitFor();
   await history.getByRole('button',{name:'Далее',exact:true}).click();await history.getByText('Страница 2 из 2; всего действий 53.',{exact:true}).waitFor();
   await expect(card.getByText(/Последующая квалификация подтверждена/)).toBeVisible();
   await page.getByRole('button',{name:'Сменить тестовый бизнес',exact:true}).click();await show.click();
   await history.getByText('Страница 1 из 1; всего действий 1.',{exact:true}).waitFor();
   await expect(history.getByText(title,{exact:true})).toHaveCount(0);
   assert.equal(writes,0);assert.equal(unexpected,0);
   console.log('GROWTH_HISTORY_SIGNED_BROWSER_OK',name,'53 exact owner records, older card, stale outcome revision, refresh, other scope, no commands');
  }finally{await context.close();}
 }
}finally{await browser.close();}
