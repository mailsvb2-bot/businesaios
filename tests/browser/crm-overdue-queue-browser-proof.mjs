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
   const total=mobile?44:45,tail=mobile?'due-042':'due-044';
   await page.goto(origin.origin);
   const show=page.getByRole('button',{name:'Проверить показатели',exact:true});
   const queue=page.locator('[aria-label="Очередь проверки обращений"]');
   const lead=id=>queue.getByRole('button',{name:'Открыть обращение № '+id,exact:true});
   const pageText=(p,t)=>'Страница '+p+' из '+Math.ceil(t/20)+'; всего просрочено '+t+'.';
   await show.click();await queue.getByText(pageText(1,total),{exact:true}).waitFor();
   await expect(lead('due-000')).toBeVisible();await expect(lead('due-019')).toBeVisible();await expect(lead('due-020')).toHaveCount(0);
   await queue.getByRole('button',{name:'Далее',exact:true}).click();await queue.getByText(pageText(2,total),{exact:true}).waitFor();
   await expect(lead('due-020')).toBeVisible();await expect(lead('due-039')).toBeVisible();await expect(lead('due-000')).toHaveCount(0);
   await queue.getByRole('button',{name:'Далее',exact:true}).click();await queue.getByText(pageText(3,total),{exact:true}).waitFor();
   const readback=page.waitForResponse(r=>r.url().includes('/leads/'+tail+'/context')&&r.request().method()==='GET');
   await expect(lead(tail)).toBeEnabled();await lead(tail).click();const actual=await readback;assert.equal(actual.status(),200);assert.equal((await actual.json()).lead_id,tail);
   await expect(page.getByLabel('Работа с лидом')).toBeVisible();
   assert.equal((await page.request.post(origin.origin+'/__fixture__/concurrent-overdue/'+name)).status(),200);
   await queue.getByRole('button',{name:'Назад',exact:true}).click();
   await page.getByText(/Страница очереди не подтверждена. Обновите показатели/).waitFor();
   await expect(lead(tail)).toHaveCount(0);
   await show.click();await queue.getByText(pageText(1,total-1),{exact:true}).waitFor();
   await queue.getByRole('button',{name:'Далее',exact:true}).click();await queue.getByText(pageText(2,total-1),{exact:true}).waitFor();
   await queue.getByRole('button',{name:'Далее',exact:true}).click();await queue.getByText(pageText(3,total-1),{exact:true}).waitFor();
   await expect(lead(tail)).toHaveCount(0);await expect(lead('due-040')).toBeVisible();
   await page.getByRole('button',{name:'Сменить тестовый бизнес',exact:true}).click();await show.click();
   await queue.getByText(pageText(1,1),{exact:true}).waitFor();
   await expect(lead('eign-due')).toBeVisible();await expect(lead('due-040')).toHaveCount(0);
   assert.equal(writes,0);assert.equal(unexpected,0);
   console.log('CRM_OVERDUE_QUEUE_SIGNED_BROWSER_OK',name,'all pages exact canonical lead stale revision refresh tenant/business owner isolation no browser writes');
  }finally{await context.close();}
 }
}finally{await browser.close();}
