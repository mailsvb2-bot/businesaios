import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,'https:');assert.equal(origin.hostname,'127.0.0.1');
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:['--disable-dev-shm-usage','--ignore-certificate-errors-spki-list='+pin]});
try{
 for(const [name,width,height,mobile] of [['desktop',1440,900,false],['mobile',390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  let writes=0, committed=0, reads=0, dropWrite=false, dropRead=false, dropBeforeCommit=false, receiptRevision=null;
  await page.route('**/*',async route=>{
   const request=route.request(),url=new URL(request.url());
   if(url.origin!==origin.origin)return route.abort();
   if(request.method()==='POST'){
    assert.equal(url.pathname,'/business-workspace/settings');writes++;
    if(dropBeforeCommit){dropBeforeCommit=false;return route.abort();}
    const response=await route.fetch();assert.equal(response.status(),200);
    committed++;
    receiptRevision=(await response.json()).organization_updated_at_ms;
    assert.ok(Number.isSafeInteger(receiptRevision));
    if(dropWrite){dropWrite=false;return route.abort();}
    return route.fulfill({response});
   }
   assert.equal(request.method(),'GET');
   if(url.pathname==='/business-workspace/settings'){
    reads++;
    if(dropRead){dropRead=false;return route.abort();}
    const response=await route.fetch();assert.equal(response.status(),200);
    const v=await response.json();
    assert.equal(v.organization_updated_at_ms,v.organization.updated_at_ms);
    if(receiptRevision!==null){assert.equal(v.organization_updated_at_ms,receiptRevision);receiptRevision=null;}
    return route.fulfill({response});
   }
   return route.continue();
  });
  try{
   await page.goto(origin.origin);
   const panel=page.getByRole('region',{name:'Настройки',exact:true});
   const sidebar=()=>expect(panel.getByText('offer_url = https://studio.invalid',{exact:true})).toBeVisible({timeout:8000});
   await sidebar();
   const nameInput=panel.getByLabel('Название бизнеса',{exact:true});
   const description=panel.locator('textarea');
   const zone=panel.locator('select');
   const save=panel.getByRole('button',{name:'Сохранить настройки',exact:true});
   const verify=async(value,body,tz)=>{
    await sidebar();
    await expect(nameInput).toHaveValue(value);
    await expect(description).toHaveValue(body);
    await expect(zone).toHaveValue(tz);
    await sidebar();
    await expect(panel.getByRole('form',{name:'Реквизиты организации'}).getByLabel('Название организации')).toHaveValue(value);
   };
   const value='Studio '+name+' amended', body='Owner description '+name, tz='Asia/Dubai';
   await nameInput.fill(value);await description.fill(body);await zone.selectOption(tz);
   await save.click();
   await expect(panel.getByText('Настройки сохранены.',{exact:true})).toBeVisible();
   await verify(value,body,tz);
   assert.equal(writes,1);
   const value2=value+' twice',body2=body+' twice',tz2='Europe/London';
   await nameInput.fill(value2);await description.fill(body2);await zone.selectOption(tz2);
   dropWrite=true;dropRead=mobile;await save.click();
   if(mobile){
    await expect(panel.getByRole('button',{name:'Проверить сохранённые настройки'})).toBeVisible();
    assert.equal(writes,2);
    await expect(save).toBeDisabled();
    await panel.getByRole('button',{name:'Проверить сохранённые настройки'}).click();
   }
   await expect(panel.getByText('Точные настройки подтверждены повторным чтением.',{exact:true})).toBeVisible();
   await verify(value2,body2,tz2);
   assert.equal(writes,2);
   // The next command never reaches the server. An unchanged readback is not
   // proof of failure; the owner explicitly abandons via a fresh GET only.
   await description.fill(body2+' not committed');
   dropBeforeCommit=true;await save.click();
   const abandon=panel.getByRole('button',{name:'Загрузить текущие настройки без повтора'});
   await expect(abandon).toBeVisible();await expect(save).toBeDisabled();
   await panel.getByRole('button',{name:'Проверить сохранённые настройки'}).click();
   await expect(abandon).toBeVisible();assert.equal(writes,3);assert.equal(committed,2);
   page.once('dialog',dialog=>dialog.accept());await abandon.click();
   await expect(panel.getByText('Команда не повторялась. Показаны текущие настройки.',{exact:true})).toBeVisible();
   await verify(value2,body2,tz2);
   assert.equal(writes,3);assert.equal(committed,2);
   await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();
   await expect(panel.getByText('offer_url = https://service.invalid',{exact:true})).toBeVisible();
   await expect(nameInput).toHaveValue('Service B');
   await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();
   await verify(value2,body2,tz2);assert.equal(writes,3);assert.equal(committed,2);
   assert.ok(reads>=4);
   console.log('BUSINESS_SETTINGS_SAVE_BROWSER_OK',name,'canonical receipt+readback, lost ACK, read-only recheck, exact scope',writes,'attempts',committed,'commits',reads,'reads');
  }finally{await context.close();}
 }
}finally{await browser.close()}
