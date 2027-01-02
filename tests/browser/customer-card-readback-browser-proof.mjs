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
  let writes=0,listFailure=true,holdDetail=false,releaseDetail,detailFailure=false,listReads=0,detailReads=0;
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url());
   if(url.origin!==origin.origin)return route.abort();
   if(route.request().method()!=='GET'){
    if(['/business-memory/summary','/business-memory/recent-runs'].includes(url.pathname))return route.abort();
    writes++;return route.abort();
   }
   if(url.pathname!=='/business-workspace/customers')return route.continue();
   const detail=url.searchParams.has('customer_id');detail?detailReads++:listReads++;
   const response=await route.fetch();assert.equal(response.status(),200);
   if(!detail&&listFailure){listFailure=false;return route.fulfill({status:503,body:'unavailable'});}
   if(detail&&holdDetail){holdDetail=false;await new Promise(r=>releaseDetail=r);}
   if(detail&&detailFailure){detailFailure=false;return route.fulfill({status:503,body:'unavailable'});}
   return route.fulfill({response});
  });
  try{
   await page.goto(origin.origin+'/#/customers');
   const panel=page.getByRole('region',{name:'Клиенты и история контактов',exact:true});
   const history=panel.locator('.customer-detail .timeline-list').last();
   await expect(panel.getByRole('alert')).toContainText('Не удалось загрузить клиентов');
   if(process.env.PROOF_BASELINE==='1'){
     await expect(panel.getByText('Клиенты появятся здесь после входящих событий из подключённых каналов.',{exact:true})).toBeVisible();
     console.log('BASELINE_FALSE_EMPTY',name);continue;
   }
   await expect(panel.getByText('Список клиентов не подтверждён.',{exact:true})).toBeVisible();
   await expect(panel.getByText('Клиенты появятся здесь после входящих событий из подключённых каналов.',{exact:true})).toHaveCount(0);
   await panel.getByRole('button',{name:'Обновить список клиентов'}).click();
   await panel.getByRole('button',{name:/CRM Primary/}).click();
   await expect(history.getByText('Customer created',{exact:true})).toBeVisible();
   holdDetail=true;detailFailure=true;
   await panel.getByRole('button',{name:'Обновить карточку'}).click();
   await expect.poll(()=>Boolean(releaseDetail)).toBe(true);
   await expect(history.getByText('Запрашиваем историю клиента…',{exact:true})).toBeVisible();
   await expect(history.getByText('Customer created',{exact:true})).toHaveCount(0);
   releaseDetail();releaseDetail=null;
   await expect(history.getByText('История клиента не подтверждена.',{exact:true})).toBeVisible();
   await expect(history.getByText('Для клиента пока нет дополнительных событий.',{exact:true})).toHaveCount(0);
   await panel.getByRole('button',{name:'Обновить карточку'}).click();
   await expect(history.getByText('Customer created',{exact:true})).toBeVisible();
   listFailure=true;
   await panel.getByRole('button',{name:'Обновить список клиентов'}).click();
   await expect(panel.getByText('Список клиентов не подтверждён.',{exact:true})).toBeVisible();
   await expect(panel.getByRole('button',{name:/CRM Primary/})).toHaveCount(0);
   await panel.getByRole('button',{name:'Обновить список клиентов'}).click();
   await expect(panel.getByRole('heading',{name:'CRM Primary',exact:true})).toBeVisible();
   await expect(history.getByText('Customer created',{exact:true})).toBeVisible();
   await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();
   await expect(panel.getByRole('button',{name:/CRM Other/})).toBeVisible();
   await expect(panel.getByRole('button',{name:/CRM Primary/})).toHaveCount(0);
   await expect(history.getByText('Customer created',{exact:true})).toBeVisible();
   assert.equal(writes,0);assert.ok(listReads>=5&&detailReads>=4);
   console.log('CUSTOMER_CARD_BROWSER_OK',name,'unknown_list unknown_history same_customer_read_recovery scoped_switch zero_writes',listReads,detailReads);
  }finally{await context.close();}
 }
}finally{await browser.close()}
